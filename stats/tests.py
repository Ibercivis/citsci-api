from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core import mail
from django.core.mail import EmailMultiAlternatives
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from users.models import SignInToken
from rest_framework.test import APITestCase

from field_forms.models import FieldForm
from markers.models import Observation
from project.models import Project
from stats import metrics
from stats.models import NotificationLog
from stats.digest import build_digest_context, digest_window
from stats.project_digest import build_project_context, project_digest_kind
from stats.tasks import send_digest, send_platform_notification, send_project_digest

# La cache por defecto es el Redis de produccion: los tests usan locmem para no escribir ahi ni
# arrastrar estado entre ejecuciones. Vale tambien para el throttle, que se apoya en la cache.
TEST_CACHES = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}


class NotificationLogTests(TestCase):
    def test_event_and_period_key_are_unique_together(self):
        """
        Es la garantia de idempotencia de todos los emails de plataforma: un reintento de rq o un
        disparo manual del comando no pueden mandar dos veces el mismo correo.
        """
        NotificationLog.objects.create(event='digest', period_key='digest-2026-09')
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                NotificationLog.objects.create(event='digest', period_key='digest-2026-09')

    def test_same_period_key_for_a_different_event_is_allowed(self):
        NotificationLog.objects.create(event='digest', period_key='2026-09')
        NotificationLog.objects.create(event='project-published', period_key='2026-09')
        self.assertEqual(NotificationLog.objects.count(), 2)

    def test_defaults(self):
        log = NotificationLog.objects.create(event='digest', period_key='digest-2026-10')
        self.assertEqual(log.status, NotificationLog.STATUS_PENDING)
        self.assertEqual(log.recipients, [])
        self.assertEqual(log.error, '')
        self.assertIsNone(log.sent_at)


def _make_project(creator, name, *, draft=False, ended=False, **kwargs):
    project = Project.objects.create(
        creator=creator, name=name, description={'default': name}, draft=draft, ended=ended, **kwargs
    )
    FieldForm.objects.create(project=project)
    return project


def _make_observation(project, *, created_at, creator=None, anonymous_id=None, platform='mobile'):
    from django.contrib.gis.geos import Point

    obs = Observation.objects.create(
        creator=creator,
        field_form=project.fieldform,
        timestamp=created_at,
        geoposition=Point(-0.88, 41.65, srid=4326),
        data=[],
        platform=platform,
        anonymous_id=anonymous_id,
    )
    # created_at es auto_now_add: para simular actividad antigua hay que escribirlo despues.
    Observation.objects.filter(pk=obs.pk).update(created_at=created_at)
    obs.refresh_from_db()
    return obs


class MetricsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.now = timezone.now()
        cls.creator = User.objects.create_user(username='creador', email='c@example.com')
        cls.activo = _make_project(cls.creator, 'Activo')
        cls.parado = _make_project(cls.creator, 'Parado')
        cls.borrador = _make_project(cls.creator, 'Borrador', draft=True)
        cls.terminado = _make_project(cls.creator, 'Terminado', ended=True)

        _make_observation(cls.activo, created_at=cls.now - timedelta(days=2))
        _make_observation(cls.activo, created_at=cls.now - timedelta(days=5),
                          anonymous_id='11111111-1111-1111-1111-111111111111', platform='web')
        _make_observation(cls.parado, created_at=cls.now - timedelta(days=200))
        # El borrador tambien recoge datos: contribucion anonima por QR.
        _make_observation(cls.borrador, created_at=cls.now - timedelta(days=1),
                          anonymous_id='22222222-2222-2222-2222-222222222222', platform='web')

    def test_project_counts(self):
        m = metrics.project_metrics(Project.objects.all(), now=self.now)
        self.assertEqual(m['total'], 4)
        self.assertEqual(m['published'], 2)      # Activo y Parado
        self.assertEqual(m['draft'], 1)
        self.assertEqual(m['ended'], 1)
        self.assertEqual(m['with_observations'], 3)

    def test_active_30d_includes_drafts_but_active_published_does_not(self):
        m = metrics.project_metrics(Project.objects.all(), now=self.now)
        self.assertEqual(m['active_30d'], 2)             # Activo + Borrador
        self.assertEqual(m['active_30d_published'], 1)   # solo Activo

    def test_abandoned_is_published_without_recent_activity(self):
        m = metrics.project_metrics(Project.objects.all(), now=self.now)
        self.assertEqual(m['abandoned'], 1)              # Parado: publicado y ultima obs hace 200 dias

    def test_activity_uses_created_at_not_the_client_timestamp(self):
        """
        Una observacion con timestamp en el futuro (reloj del movil mal puesto) no puede hacer que
        un proyecto parado parezca activo: la actividad se mide con created_at, que pone el servidor.
        """
        obs = Observation.objects.filter(field_form__project=self.parado).first()
        obs.timestamp = self.now + timedelta(days=3650)
        obs.save(update_fields=['timestamp'])
        m = metrics.project_metrics(Project.objects.all(), now=self.now)
        self.assertEqual(m['active_30d'], 2)
        self.assertEqual(m['abandoned'], 1)

    def test_observation_counts_are_not_inflated_by_the_image_join(self):
        m = metrics.observation_metrics(Observation.objects.all(), now=self.now)
        self.assertEqual(m['total'], 4)
        self.assertEqual(m['anonymous'], 2)
        self.assertEqual(m['by_platform'], {'mobile': 2, 'web': 2, 'unknown': 0})
        self.assertEqual(m['with_images'], 0)
        self.assertEqual(m['with_audio'], 0)

    def test_timeseries_fills_gaps_and_accumulates_from_before(self):
        since = self.now - timedelta(days=90)
        series, cumulative = metrics.timeseries(
            Observation.objects.all(), 'created_at', since, self.now, 'month')
        self.assertGreaterEqual(len(series), 3)
        self.assertEqual([p['period'] for p in series], [p['period'] for p in cumulative])
        # La observacion de hace 200 dias queda fuera del rango pero cuenta en el acumulado.
        self.assertEqual(cumulative[0]['count'] - series[0]['count'], 1)
        self.assertEqual(cumulative[-1]['count'], 4)

    def test_timeseries_of_an_empty_range_is_empty(self):
        series, cumulative = metrics.timeseries(
            Observation.objects.all(), 'created_at', self.now, self.now, 'month')
        self.assertEqual(series, [])
        self.assertEqual(cumulative, [])

    def test_top_projects_orders_by_observations(self):
        top = metrics.top_projects(Project.objects.all())
        self.assertEqual(top[0]['name'], 'Activo')
        self.assertEqual(top[0]['observations'], 2)
        self.assertNotIn('Terminado', [p['name'] for p in top])  # sin observaciones, fuera

    def test_top_creators_never_exposes_the_email(self):
        top = metrics.top_creators(Project.objects.all())
        self.assertEqual(top[0]['username'], 'creador')
        self.assertEqual(top[0]['observations'], 4)
        self.assertNotIn('email', top[0])


@override_settings(CACHES=TEST_CACHES)
class PlatformStatsViewTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.url = reverse('stats_platform')
        cls.staff = User.objects.create_user(username='staff', email='s@example.com', is_staff=True)
        cls.normal = User.objects.create_user(username='pepe', email='p@example.com')
        cls.staff_token = SignInToken.objects.create(user=cls.staff)
        cls.normal_token = SignInToken.objects.create(user=cls.normal)
        project = _make_project(cls.staff, 'Uno')
        _make_observation(project, created_at=timezone.now() - timedelta(days=1),
                          anonymous_id='33333333-3333-3333-3333-333333333333')

    def setUp(self):
        from django.core.cache import cache
        cache.clear()

    def test_requires_authentication(self):
        self.assertEqual(self.client.get(self.url).status_code, 401)

    def test_a_normal_user_gets_403(self):
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {self.normal_token.key}')
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_staff_gets_the_payload(self):
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {self.staff_token.key}')
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        for block in ('projects', 'observations', 'users', 'organizations', 'engagement',
                      'series', 'top', 'period'):
            self.assertIn(block, response.data)
        self.assertEqual(response.data['projects']['total'], 1)
        self.assertEqual(response.data['observations']['anonymous'], 1)

    def test_anonymous_id_is_never_exposed(self):
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {self.staff_token.key}')
        body = self.client.get(self.url).content.decode()
        self.assertNotIn('33333333-3333-3333-3333-333333333333', body)
        self.assertNotIn('anonymous_id', body)

    def test_invalid_params_return_400(self):
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {self.staff_token.key}')
        self.assertEqual(self.client.get(self.url, {'granularity': 'siglo'}).status_code, 400)
        self.assertEqual(self.client.get(self.url, {'from': 'ayer'}).status_code, 400)
        self.assertEqual(
            self.client.get(self.url, {'from': '2026-05-01', 'to': '2026-01-01'}).status_code, 400)

    def test_second_call_is_served_from_cache_and_refresh_skips_it(self):
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {self.staff_token.key}')
        self.assertFalse(self.client.get(self.url).data['cached'])
        self.assertTrue(self.client.get(self.url).data['cached'])
        self.assertFalse(self.client.get(self.url, {'refresh': '1'}).data['cached'])

    def test_query_count_is_bounded(self):
        """
        Blindaje contra el N+1 de Project.contributions, que hace un count() por proyecto. Si esto
        salta, alguien ha metido un bucle de queries en metrics.py.
        """
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {self.staff_token.key}')
        with self.assertNumQueries(33):
            self.client.get(self.url)


@override_settings(CACHES=TEST_CACHES)
class ProjectLevelStatsTests(APITestCase):
    """
    Los tres niveles de visibilidad: publico (ya existia), proyecto (creador + administradores) y
    plataforma (is_staff). Aqui se fija el del medio.
    """

    @classmethod
    def setUpTestData(cls):
        from project.models import ProjectMembership

        cls.creator = User.objects.create_user(username='duena', email='d@example.com')
        cls.admin = User.objects.create_user(username='admina', email='a@example.com')
        cls.member = User.objects.create_user(username='miembro', email='m@example.com')
        cls.stranger = User.objects.create_user(username='ajena', email='x@example.com')
        cls.other_creator = User.objects.create_user(username='otra', email='o@example.com')

        cls.project = _make_project(cls.creator, 'Mío')
        cls.project.administrators.add(cls.admin)
        ProjectMembership.objects.create(project=cls.project, user=cls.member)

        cls.other = _make_project(cls.other_creator, 'Ajeno')

        _make_observation(cls.project, created_at=timezone.now() - timedelta(days=1),
                          creator=cls.member)
        _make_observation(cls.project, created_at=timezone.now() - timedelta(days=3),
                          anonymous_id='44444444-4444-4444-4444-444444444444', platform='web')
        _make_observation(cls.other, created_at=timezone.now() - timedelta(days=1),
                          creator=cls.other_creator)

        cls.tokens = {u.username: SignInToken.objects.create(user=u).key
                      for u in (cls.creator, cls.admin, cls.member, cls.stranger, cls.other_creator)}
        cls.project_url = reverse('stats_project', args=[cls.project.id])
        cls.me_url = reverse('stats_me')

    def setUp(self):
        from django.core.cache import cache
        cache.clear()

    def _as(self, username):
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {self.tokens[username]}')

    # --- /api/project/<pk>/stats/ ---

    def test_anonymous_gets_401(self):
        self.client.credentials()
        self.assertEqual(self.client.get(self.project_url).status_code, 401)

    def test_creator_and_admin_get_200(self):
        for username in ('duena', 'admina'):
            self._as(username)
            self.assertEqual(self.client.get(self.project_url).status_code, 200, username)

    def test_member_is_denied(self):
        """Decidido: los miembros NO ven el nivel de proyecto, solo el público y lo suyo."""
        self._as('miembro')
        self.assertEqual(self.client.get(self.project_url).status_code, 403)

    def test_stranger_is_denied(self):
        self._as('ajena')
        self.assertEqual(self.client.get(self.project_url).status_code, 403)

    def test_project_payload(self):
        self._as('duena')
        data = self.client.get(self.project_url).data
        self.assertEqual(data['project']['id'], self.project.id)
        self.assertEqual(data['observations']['total'], 2)
        self.assertEqual(
            {k: data['contributors'][k] for k in ('registered', 'anonymous', 'total')},
            {'registered': 1, 'anonymous': 1, 'total': 2})
        # el desglose nuevos/recurrentes es el mismo que enseña el correo mensual
        self.assertIn('new', data['contributors'])
        self.assertIn('recurring', data['contributors'])
        self.assertIsNotNone(data['span']['first_observation'])
        # Los rankings entre proyectos son exclusivos del nivel de plataforma.
        self.assertNotIn('top', data)

    def test_project_stats_never_expose_the_anonymous_id(self):
        self._as('duena')
        body = self.client.get(self.project_url).content.decode()
        self.assertNotIn('44444444-4444-4444-4444-444444444444', body)
        self.assertNotIn('anonymous_id', body)

    def test_404_for_a_project_that_does_not_exist(self):
        self._as('duena')
        self.assertEqual(self.client.get(reverse('stats_project', args=[999999])).status_code, 404)

    # --- /api/stats/me/ ---

    def test_me_only_counts_my_projects(self):
        self._as('duena')
        data = self.client.get(self.me_url).data
        self.assertEqual(data['projects']['total'], 1)
        self.assertEqual(data['observations']['total'], 2)
        self.assertEqual([p['id'] for p in data['per_project']], [self.project.id])

    def test_me_includes_projects_i_administrate(self):
        self._as('admina')
        data = self.client.get(self.me_url).data
        self.assertEqual([p['id'] for p in data['per_project']], [self.project.id])

    def test_me_is_empty_for_someone_without_projects(self):
        self._as('ajena')
        data = self.client.get(self.me_url).data
        self.assertEqual(data['projects']['total'], 0)
        self.assertEqual(data['per_project'], [])

    def test_me_does_not_leak_other_peoples_projects(self):
        self._as('duena')
        body = self.client.get(self.me_url).content.decode()
        self.assertNotIn('Ajeno', body)

    def test_me_has_no_cross_project_ranking(self):
        self._as('duena')
        self.assertNotIn('top', self.client.get(self.me_url).data)

    def test_per_project_marks_activity(self):
        self._as('duena')
        row = self.client.get(self.me_url).data['per_project'][0]
        self.assertTrue(row['active_30d'])
        self.assertEqual(row['observations'], 2)
        self.assertTrue(row['published'])


@override_settings(CACHES=TEST_CACHES)
class ProjectEventTests(APITestCase):
    """
    El ciclo de vida de un proyecto y los avisos que genera. `draft` es reversible, asi que lo que
    se fija aqui es que published_at NO se reescriba y que cada transicion sea su propia fila.
    """

    @classmethod
    def setUpTestData(cls):
        cls.creator = User.objects.create_user(username='autora', email='a@example.com')
        cls.token = SignInToken.objects.create(user=cls.creator)

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {self.token.key}')
        self.project = _make_project(self.creator, 'Ciclo', draft=True)
        # El serializer exige mas de 10 observaciones para dejar publicar un proyecto.
        for _ in range(11):
            _make_observation(self.project, created_at=timezone.now(), creator=self.creator)
        self.url = f'/api/project/{self.project.id}/'

    def _patch(self, **payload):
        with patch('stats.events._enqueue') as enqueue:
            response = self.client.patch(self.url, payload, format='json')
        self.project.refresh_from_db()
        return response, enqueue

    def test_publishing_records_one_event_and_sets_published_at(self):
        response, enqueue = self._patch(draft=False)
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(self.project.published_at)
        self.assertEqual(self.project.status_log.filter(event='published').count(), 1)
        self.assertEqual(enqueue.call_count, 1)
        self.assertEqual(enqueue.call_args[0][0], 'project-published')

    def test_saving_an_already_published_project_records_nothing(self):
        self._patch(draft=False)
        _, enqueue = self._patch(name='Ciclo renombrado')
        self.assertEqual(enqueue.call_count, 0)
        self.assertEqual(self.project.status_log.filter(event='published').count(), 1)

    def test_unpublishing_records_its_own_event(self):
        self._patch(draft=False)
        _, enqueue = self._patch(draft=True)
        self.assertEqual(enqueue.call_args[0][0], 'project-unpublished')
        self.assertEqual(self.project.status_log.filter(event='unpublished').count(), 1)

    def test_full_cycle_keeps_the_first_published_at(self):
        """draft -> publicado -> draft -> publicado: 3 eventos, y published_at el de la primera."""
        self._patch(draft=False)
        first_published_at = self.project.published_at
        self._patch(draft=True)
        _, enqueue = self._patch(draft=False)

        self.assertEqual(self.project.published_at, first_published_at)
        self.assertEqual(enqueue.call_args[0][0], 'project-republished')
        events = list(self.project.status_log.order_by('at', 'id').values_list('event', flat=True))
        self.assertEqual(events, ['published', 'unpublished', 'published'])

    def test_each_transition_has_its_own_idempotency_key(self):
        self._patch(draft=False)
        self._patch(draft=True)
        _, enqueue = self._patch(draft=False)
        keys = [
            call[0][1] for call in enqueue.call_args_list
        ]
        self.assertEqual(len(keys), len(set(keys)), 'las claves de idempotencia no pueden repetirse')

    def test_ending_and_reopening(self):
        _, enqueue = self._patch(ended=True)
        self.assertEqual(enqueue.call_args[0][0], 'project-ended')
        _, enqueue = self._patch(ended=False)
        self.assertEqual(enqueue.call_args[0][0], 'project-reopened')


@override_settings(
    CACHES=TEST_CACHES,
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    PLATFORM_NOTIFICATION_EMAILS=['uno@example.com', 'dos@example.com'],
)
class SendPlatformNotificationTests(TestCase):
    def setUp(self):
        mail.outbox = []

    def _context(self):
        return {'project_id': 7, 'project_name': 'Proyecto', 'creator': 'autora',
                'created_at': '2026-09-10T10:00:00', 'published_at': '', 'draft': False,
                'ended': False, 'url': 'https://example.com/project/7', 'event_label': 'publicado'}

    def test_sends_the_email_and_records_it(self):
        send_platform_notification('project-published', 'project-status-1', self._context())
        # Un correo por destinatario, cada uno con su dirección y sin ver la del otro.
        self.assertEqual(len(mail.outbox), 2)
        self.assertIn('Proyecto publicado: Proyecto', mail.outbox[0].subject)
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ['dos@example.com', 'uno@example.com'])
        log = NotificationLog.objects.get(event='project-published', period_key='project-status-1')
        self.assertEqual(log.status, NotificationLog.STATUS_SENT)
        self.assertIsNotNone(log.sent_at)

    def test_a_repeated_job_does_not_send_twice(self):
        """Es el motivo de existir de NotificationLog: rq reintenta y el correo no puede duplicarse."""
        send_platform_notification('project-published', 'project-status-1', self._context())
        send_platform_notification('project-published', 'project-status-1', self._context())
        self.assertEqual(len(mail.outbox), 2)   # 2 destinatarios, una sola tanda
        self.assertEqual(NotificationLog.objects.count(), 1)

    def test_a_different_transition_does_send(self):
        send_platform_notification('project-published', 'project-status-1', self._context())
        send_platform_notification('project-republished', 'project-status-9', self._context())
        self.assertEqual(len(mail.outbox), 4)   # 2 avisos x 2 destinatarios

    @override_settings(PLATFORM_NOTIFICATION_EMAILS=[])
    def test_without_recipients_it_records_the_failure_instead_of_crashing(self):
        send_platform_notification('project-published', 'project-status-2', self._context())
        self.assertEqual(len(mail.outbox), 0)
        log = NotificationLog.objects.get(period_key='project-status-2')
        self.assertEqual(log.status, NotificationLog.STATUS_FAILED)
        self.assertIn('vacio', log.error)

    def test_organization_event(self):
        send_platform_notification('organization-created', 'organization-3', {
            'organization_id': 3, 'organization_name': 'Ibercivis', 'creator': 'fran',
            'event_label': 'creada', 'url': 'https://example.com/organization/3'})
        self.assertIn('Nueva organizacion: Ibercivis', mail.outbox[0].subject)

    def test_milestone_event(self):
        context = self._context()
        context.update(milestone=100, event_label='ha alcanzado 100 observaciones')
        send_platform_notification('project-milestone', 'project-7-milestone-100', context)
        self.assertIn('Proyecto: 100 observaciones', mail.outbox[0].subject)


class QueueIsolationTests(TestCase):
    """
    Guardarraíl: `manage.py test` no puede encolar en la cola de producción.

    Pasó el 2026-09-10 — la suite metió 8 jobs `project-milestone` en la cola real, de proyectos
    que solo existen en la base de test. Fallaron porque el worker aún no tenía el módulo, pero con
    el código ya desplegado habrían salido correos de verdad a los cuatro destinatarios.
    """

    def test_the_queue_points_to_a_scratch_redis_db_while_testing(self):
        from django.conf import settings
        self.assertEqual(settings.RQ_QUEUES['citisciapi']['DB'], 15)


@override_settings(
    CACHES=TEST_CACHES,
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    PLATFORM_NOTIFICATION_EMAILS=['uno@example.com'],
)
class DigestTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.creator = User.objects.create_user(username='digestera', email='d@example.com')
        cls.project = _make_project(cls.creator, 'Con actividad')
        cls.now = timezone.now()
        _make_observation(cls.project, created_at=cls.now - timedelta(days=3))
        _make_observation(cls.project, created_at=cls.now - timedelta(days=100))

    def setUp(self):
        mail.outbox = []

    def test_window_falls_back_to_the_nominal_period_when_there_is_no_previous_digest(self):
        since, until = digest_window('fortnightly', now=self.now)
        self.assertEqual((until - since).days, 15)
        since, until = digest_window('month', now=self.now)
        self.assertEqual((until - since).days, 30)

    def test_window_starts_at_the_last_successful_digest(self):
        """
        Lo que evita los agujeros: si se perdió un envío, el siguiente cubre el hueco entero en vez
        de mirar solo los últimos 15 días.
        """
        NotificationLog.objects.create(
            event='digest', period_key='digest-viejo', status=NotificationLog.STATUS_SENT,
            sent_at=self.now - timedelta(days=40))
        since, until = digest_window('fortnightly', now=self.now)
        self.assertEqual((until - since).days, 40)

    def test_a_failed_digest_does_not_move_the_window(self):
        NotificationLog.objects.create(
            event='digest', period_key='digest-fallido', status=NotificationLog.STATUS_FAILED,
            sent_at=self.now - timedelta(days=3))
        since, until = digest_window('fortnightly', now=self.now)
        self.assertEqual((until - since).days, 15)

    def test_context_counts_only_the_window(self):
        context = build_digest_context('fortnightly', now=self.now)
        self.assertEqual(context['new_observations'], 1)   # la de hace 100 días queda fuera
        self.assertEqual(context['total_observations'], 2)
        self.assertEqual(context['top_projects'][0]['observations'], 1)

    def test_send_digest_sends_once_and_is_idempotent(self):
        send_digest('fortnightly')
        send_digest('fortnightly')
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('Resumen quincenal', mail.outbox[0].subject)
        log = NotificationLog.objects.get(event='digest')
        self.assertEqual(log.status, NotificationLog.STATUS_SENT)

    def test_the_subject_states_the_exact_range(self):
        send_digest('fortnightly')
        since, until = digest_window('fortnightly')
        self.assertIn(until.date().isoformat(), mail.outbox[0].subject)

    @override_settings(PLATFORM_NOTIFICATION_EMAILS=[])
    def test_without_recipients_it_records_the_failure(self):
        send_digest('fortnightly')
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(NotificationLog.objects.get(event='digest').status,
                         NotificationLog.STATUS_FAILED)

    def test_dry_run_neither_sends_nor_writes_a_log(self):
        out = StringIO()
        call_command('send_stats_digest', '--dry-run', stdout=out)
        self.assertIn('DRY RUN', out.getvalue())
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(NotificationLog.objects.count(), 0)

    def test_the_command_sends(self):
        call_command('send_stats_digest', stdout=StringIO())
        self.assertEqual(len(mail.outbox), 1)


class SchedulerRegistrationTests(TestCase):
    """
    El calendario vive en run_scheduler.py, en git, no solo en Redis. Estos tests van contra la
    DB 15 de Redis, la de pruebas, gracias al aislamiento de RQ_QUEUES.
    """

    def _scheduler(self):
        import django_rq
        return django_rq.get_scheduler('citisciapi')

    def tearDown(self):
        scheduler = self._scheduler()
        for job in scheduler.get_jobs():
            if job.id.startswith('geonity-'):
                scheduler.cancel(job)

    def test_register_only_registers_the_digest_with_a_fixed_id(self):
        call_command('run_scheduler', '--register-only', stdout=StringIO())
        ids = [job.id for job in self._scheduler().get_jobs()]
        self.assertIn('geonity-digest-monthly', ids)

    def test_registering_twice_does_not_duplicate(self):
        """Reiniciar el proceso no puede dejar dos veces el mismo trabajo periódico."""
        call_command('run_scheduler', '--register-only', stdout=StringIO())
        call_command('run_scheduler', '--register-only', stdout=StringIO())
        ids = [job.id for job in self._scheduler().get_jobs() if job.id.startswith('geonity-')]
        self.assertEqual(ids.count('geonity-digest-monthly'), 1)


class SchedulerTimezoneTests(TestCase):
    """
    La trampa de la zona horaria, fijada por escrito: Django sobrescribe TZ con su TIME_ZONE al
    cargar los settings, así que ponerlo solo en supervisord no sirve. Hay que re-fijarlo después.
    """

    def setUp(self):
        import os, time
        self._tz = os.environ.get('TZ')
        self.addCleanup(self._restore)

    def _restore(self):
        import os, time
        if self._tz is None:
            os.environ.pop('TZ', None)
        else:
            os.environ['TZ'] = self._tz
        time.tzset()

    def test_the_premise_of_the_problem(self):
        """
        Django fuerza el TZ del proceso a su TIME_ZONE, que aquí es UTC, mientras que los envíos se
        quieren en hora de Madrid. De esa diferencia nace todo lo demás. (No se comprueba
        `time.tzname` aquí: es estado global del proceso y cualquier otro test puede haberlo tocado.)
        """
        from django.conf import settings
        self.assertEqual(settings.TIME_ZONE, 'UTC')
        self.assertEqual(settings.PLATFORM_NOTIFICATION_TIMEZONE, 'Europe/Madrid')

    def test_apply_scheduler_timezone_switches_the_process_to_madrid(self):
        import time
        from stats.management.commands.run_scheduler import apply_scheduler_timezone
        self.assertEqual(apply_scheduler_timezone(), 'Europe/Madrid')
        self.assertIn(time.tzname[0], ('CET', 'CEST'))

    def test_the_cron_lands_at_08_00_local_in_both_halves_of_the_year(self):
        """08:00 locales todo el año: 06:00 UTC en verano, 07:00 UTC en invierno."""
        import datetime
        import crontab
        import dateutil.tz
        from zoneinfo import ZoneInfo
        from stats.management.commands.run_scheduler import apply_scheduler_timezone

        apply_scheduler_timezone()
        for ahora, utc_esperado in ((datetime.datetime(2026, 7, 10, 3, 0), 6),
                                    (datetime.datetime(2027, 1, 10, 3, 0), 7)):
            siguiente = crontab.CronTab('0 8 1 * *').next(
                now=ahora, return_datetime=True).astimezone(dateutil.tz.tzlocal())
            self.assertEqual(siguiente.hour, 8)
            self.assertEqual(siguiente.astimezone(ZoneInfo('UTC')).hour, utc_esperado)


@override_settings(CACHES=TEST_CACHES, PLATFORM_NOTIFICATION_EMAILS=['uno@example.com'])
class DigestInsightsTests(TestCase):
    """Comparación con el periodo anterior y datos de los gráficos."""

    @classmethod
    def setUpTestData(cls):
        cls.now = timezone.now()
        cls.creator = User.objects.create_user(username='insights', email='i@example.com')
        cls.project = _make_project(cls.creator, 'Evolución')
        # 2 en la quincena actual, 4 en la anterior -> caída del 50%
        for days in (1, 2):
            _make_observation(cls.project, created_at=cls.now - timedelta(days=days),
                              creator=cls.creator)
        for days in (17, 18, 19, 20):
            _make_observation(cls.project, created_at=cls.now - timedelta(days=days),
                              platform='web')

    def _context(self):
        return build_digest_context('fortnightly', now=self.now)

    def test_headline_compares_against_the_previous_window(self):
        observaciones = self._context()['headline'][0]
        self.assertEqual(observaciones['value'], 2)
        self.assertEqual(observaciones['previous'], 4)
        self.assertEqual(observaciones['delta_pct'], -50)
        self.assertEqual(observaciones['direction'], 'down')

    def test_no_percentage_is_invented_when_there_is_no_baseline(self):
        """Con 0 en el periodo anterior no hay porcentaje posible: se dice, no se inventa."""
        proyectos = self._context()['headline'][2]
        self.assertEqual(proyectos['previous'], 0)
        self.assertIsNone(proyectos['delta_pct'])

    def test_there_are_exactly_six_bars_per_chart(self):
        """
        Se arranca el día 1 del mes correspondiente. Con `until - 30*6 días` salían 7 barras y la
        primera era un mes a medias, o sea una caída falsa al principio de la serie.
        """
        for chart in self._context()['charts']:
            self.assertEqual(len(chart['bars']), 6, chart['title'])

    def test_bar_heights_are_scaled_to_the_maximum(self):
        bars = self._context()['charts'][0]['bars']
        alturas = [b['height'] for b in bars if b['count']]
        self.assertEqual(max(alturas), 80)
        self.assertTrue(all(b['height'] == 1 for b in bars if not b['count']))

    def test_the_platform_split_covers_the_period_not_all_of_history(self):
        context = self._context()
        self.assertEqual(sum(context['platform'].values()), context['new_observations'])
        self.assertEqual(context['platform']['web'], 0)          # las de web son del periodo anterior
        self.assertEqual(context['platform_all_time']['web'], 4)

    def test_contributors_are_counted_within_the_period(self):
        self.assertEqual(self._context()['contributors']['registered'], 1)


class AbandonedProjectsTests(TestCase):
    """
    Con el nombre delante el dato es accionable: "1 abandonado" no dice nada, "Flood2Now lleva 342
    días parado" sí.
    """

    @classmethod
    def setUpTestData(cls):
        cls.now = timezone.now()
        cls.creator = User.objects.create_user(username='dueña', email='d@example.com')
        cls.parado = _make_project(cls.creator, 'Parado hace mucho')
        cls.vivo = _make_project(cls.creator, 'Al día')
        cls.nunca = _make_project(cls.creator, 'Nunca recibió nada')
        cls.borrador = _make_project(cls.creator, 'Borrador viejo', draft=True)
        cls.terminado = _make_project(cls.creator, 'Terminado', ended=True)

        _make_observation(cls.parado, created_at=cls.now - timedelta(days=200))
        _make_observation(cls.vivo, created_at=cls.now - timedelta(days=2))
        _make_observation(cls.borrador, created_at=cls.now - timedelta(days=300))

    def _names(self):
        return [p['name'] for p in metrics.abandoned_projects(Project.objects.all(), now=self.now)]

    def test_lists_the_stale_published_project_with_its_days(self):
        rows = metrics.abandoned_projects(Project.objects.all(), now=self.now)
        parado = next(p for p in rows if p['name'] == 'Parado hace mucho')
        self.assertEqual(parado['days'], 200)

    def test_a_project_that_never_received_anything_appears_with_no_days(self):
        rows = metrics.abandoned_projects(Project.objects.all(), now=self.now)
        nunca = next(p for p in rows if p['name'] == 'Nunca recibió nada')
        self.assertIsNone(nunca['days'])

    def test_active_drafts_and_ended_projects_are_left_out(self):
        """Un borrador parado no es un problema, y uno terminado lo está a propósito."""
        names = self._names()
        self.assertNotIn('Al día', names)
        self.assertNotIn('Borrador viejo', names)
        self.assertNotIn('Terminado', names)

    def test_it_matches_the_abandoned_count(self):
        contados = metrics.project_metrics(Project.objects.all(), now=self.now)['abandoned']
        self.assertEqual(len(self._names()), contados)

    def test_the_digest_carries_the_names(self):
        context = build_digest_context('month', now=self.now)
        self.assertIn('Parado hace mucho', [p['name'] for p in context['abandoned_projects']])


@override_settings(
    CACHES=TEST_CACHES,
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    PLATFORM_CONTACT_EMAIL='info@ibercivis.es',
)
class ProjectDigestTests(TestCase):
    """
    El informe mensual por proyecto, y a quién NO se le manda: un borrador parado no es un proyecto
    abandonado, es uno que aún no ha salido. En producción hay 24 borradores sin actividad frente a
    1 publicado; avisarles a todos sería ruido del que acaba en spam.
    """

    @classmethod
    def setUpTestData(cls):
        cls.now = timezone.now()
        cls.creator = User.objects.create_user(username='creadora', email='c@example.com')
        cls.admin = User.objects.create_user(username='admina2', email='a@example.com')

        cls.activo = _make_project(cls.creator, 'Con actividad')
        cls.activo.administrators.add(cls.admin)
        _make_observation(cls.activo, created_at=cls.now - timedelta(days=2), creator=cls.creator)
        _make_observation(cls.activo, created_at=cls.now - timedelta(days=3),
                          anonymous_id='66666666-6666-6666-6666-666666666666', platform='web')

        cls.parado = _make_project(cls.creator, 'Publicado y parado')
        _make_observation(cls.parado, created_at=cls.now - timedelta(days=200), creator=cls.creator)

        cls.borrador = _make_project(cls.creator, 'Borrador parado', draft=True)
        cls.terminado = _make_project(cls.creator, 'Terminado', ended=True)

    def setUp(self):
        mail.outbox = []

    # --- a quién le toca qué ---

    def test_a_project_with_activity_gets_the_report(self):
        self.assertEqual(project_digest_kind(self.activo, 'month', now=self.now), 'report')

    def test_a_published_stale_project_gets_the_nudge(self):
        self.assertEqual(project_digest_kind(self.parado, 'month', now=self.now), 'inactive')

    def test_a_stale_draft_gets_nothing(self):
        self.assertIsNone(project_digest_kind(self.borrador, 'month', now=self.now))

    def test_an_ended_project_gets_nothing(self):
        self.assertIsNone(project_digest_kind(self.terminado, 'month', now=self.now))

    def test_the_flag_turns_it_off(self):
        self.activo.email_monthly_stats = False
        self.activo.save(update_fields=['email_monthly_stats'])
        self.assertIsNone(project_digest_kind(self.activo, 'month', now=self.now))

    # --- contenido ---

    def test_the_report_goes_to_creator_and_administrators(self):
        send_project_digest(self.activo.id, 'month')
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ['a@example.com', 'c@example.com'])
        self.assertIn('Con actividad', mail.outbox[0].subject)

    def test_new_and_recurring_contributors(self):
        context = build_project_context(self.activo, 'month', now=self.now)
        # una con cuenta y una anónima, las dos estrenándose en el proyecto
        self.assertEqual(
            {k: context['contributors'][k] for k in ('new', 'recurring', 'total')},
            {'new': 2, 'recurring': 0, 'total': 2})

    def test_a_contributor_from_before_counts_as_recurring(self):
        _make_observation(self.activo, created_at=self.now - timedelta(days=200),
                          creator=self.creator)
        context = build_project_context(self.activo, 'month', now=self.now)
        self.assertEqual(context['contributors']['recurring'], 1)
        self.assertEqual(context['contributors']['new'], 1)

    def test_the_nudge_can_be_replied_to_and_says_where(self):
        """El pie de 'no responder' no vale en un correo que invita a responder."""
        send_project_digest(self.parado.id, 'month')
        message = mail.outbox[0]
        self.assertEqual(message.reply_to, ['info@ibercivis.es'])
        self.assertIn('sin actividad', message.subject)
        self.assertIn('info@ibercivis.es', message.alternatives[0][0])
        self.assertNotIn('por favor no responder', message.alternatives[0][0])

    def test_the_report_keeps_the_do_not_reply_footer(self):
        send_project_digest(self.activo.id, 'month')
        self.assertEqual(mail.outbox[0].reply_to, [])
        self.assertIn('no responder', mail.outbox[0].alternatives[0][0])

    def test_the_project_report_never_exposes_the_anonymous_id(self):
        send_project_digest(self.activo.id, 'month')
        self.assertNotIn('66666666-6666-6666-6666-666666666666',
                         mail.outbox[0].alternatives[0][0])

    # --- tope de avisos ---

    def test_the_nudge_stops_after_three_in_a_row(self):
        """Repetirlo cada mes durante años es acoso, y el spam se paga en reputación de SES."""
        for n in range(3):
            NotificationLog.objects.create(
                event='project-inactive', period_key=f'project-{self.parado.id}-inactive-{n}',
                status=NotificationLog.STATUS_SENT)
        self.assertIsNone(project_digest_kind(self.parado, 'month', now=self.now))

    def test_activity_resets_the_nudge_counter(self):
        for n in range(3):
            NotificationLog.objects.create(
                event='project-inactive', period_key=f'project-{self.parado.id}-inactive-{n}',
                status=NotificationLog.STATUS_SENT)
        NotificationLog.objects.create(
            event='project-digest', period_key=f'project-{self.parado.id}-digest-x',
            status=NotificationLog.STATUS_SENT)
        self.assertEqual(project_digest_kind(self.parado, 'month', now=self.now), 'inactive')

    def test_sending_twice_for_the_same_period_sends_one_round(self):
        send_project_digest(self.activo.id, 'month')
        send_project_digest(self.activo.id, 'month')
        self.assertEqual(len(mail.outbox), 2)   # los 2 destinatarios, una sola vez

    def test_a_project_without_any_email_records_the_failure(self):
        huerfano = _make_project(User.objects.create_user(username='sinmail'), 'Sin correo')
        _make_observation(huerfano, created_at=self.now - timedelta(days=1))
        send_project_digest(huerfano.id, 'month')
        self.assertEqual(len(mail.outbox), 0)
        log = NotificationLog.objects.get(period_key__startswith=f'project-{huerfano.id}-digest-')
        self.assertEqual(log.status, NotificationLog.STATUS_FAILED)


@override_settings(
    CACHES=TEST_CACHES,
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    PLATFORM_NOTIFICATION_EMAILS=['uno@example.com', 'dos@example.com', 'tres@example.com'],
)
class RecipientPrivacyTests(TestCase):
    """
    Nadie puede ver la dirección de nadie. Un informe de proyecto puede tener 37 administradores de
    organizaciones distintas; meterlos a todos en el To sería enseñar 37 direcciones ajenas a cada
    uno. Y con CCO un rebote no diría qué dirección falló, que es justo lo que necesita SES.
    """

    def setUp(self):
        mail.outbox = []

    def test_one_message_per_recipient(self):
        send_digest('month')
        self.assertEqual(len(mail.outbox), 3)
        for message in mail.outbox:
            self.assertEqual(len(message.to), 1)

    def test_nobody_sees_anybody_elses_address(self):
        send_digest('month')
        for message in mail.outbox:
            otras = {'uno@example.com', 'dos@example.com', 'tres@example.com'} - set(message.to)
            cuerpo = message.body + message.alternatives[0][0] + str(message.to) + str(message.cc) + str(message.bcc)
            for direccion in otras:
                self.assertNotIn(direccion, cuerpo)

    def test_no_bcc_is_used(self):
        send_digest('month')
        for message in mail.outbox:
            self.assertEqual(message.bcc, [])
            self.assertEqual(message.cc, [])

    def test_a_project_report_also_goes_one_by_one(self):
        creator = User.objects.create_user(username='c1', email='c1@example.com')
        admin = User.objects.create_user(username='a1', email='a1@example.com')
        project = _make_project(creator, 'Con dos admins')
        project.administrators.add(admin)
        _make_observation(project, created_at=timezone.now() - timedelta(days=1), creator=creator)
        mail.outbox = []
        send_project_digest(project.id, 'month')
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ['a1@example.com', 'c1@example.com'])
        for message in mail.outbox:
            self.assertEqual(len(message.to), 1)

    def test_one_bad_address_does_not_block_the_others(self):
        """Y el log dice cuál falló, que es para lo que sirve."""
        from unittest.mock import patch
        original = EmailMultiAlternatives.send

        def falla_para_dos(self, *args, **kwargs):
            if self.to == ['dos@example.com']:
                raise RuntimeError('dirección rechazada')
            return original(self, *args, **kwargs)

        with patch.object(EmailMultiAlternatives, 'send', falla_para_dos):
            send_digest('month')
        self.assertEqual(len(mail.outbox), 2)
        log = NotificationLog.objects.get(event='digest')
        self.assertEqual(log.status, NotificationLog.STATUS_SENT)
        self.assertIn('dos@example.com', log.error)


@override_settings(
    CACHES=TEST_CACHES,
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    PLATFORM_NOTIFICATION_EMAILS=['es@example.com', 'en@example.com', 'sinidioma@example.com'],
)
class RecipientLanguageTests(APITestCase):
    """
    Cada uno recibe el correo en SU idioma, no en el de quien disparó la acción ni en uno fijo.
    Esto solo es posible desde que se manda un correo por persona.
    """

    @classmethod
    def setUpTestData(cls):
        for username, email, idioma in (('espanola', 'es@example.com', 'es'),
                                        ('british', 'en@example.com', 'en'),
                                        ('nadie', 'sinidioma@example.com', '')):
            user = User.objects.create_user(username=username, email=email)
            user.profile.language = idioma
            user.profile.save()

    def setUp(self):
        mail.outbox = []

    def test_the_language_field_starts_empty(self):
        user = User.objects.create_user(username='nueva', email='n@example.com')
        self.assertEqual(user.profile.language, '')

    def test_grouping_uses_the_profile_and_falls_back(self):
        from stats.tasks import _group_by_language
        grupos = _group_by_language(
            ['es@example.com', 'en@example.com', 'sinidioma@example.com'], 'es')
        self.assertEqual(sorted(grupos['es']), ['es@example.com', 'sinidioma@example.com'])
        self.assertEqual(grupos['en'], ['en@example.com'])

    def test_an_unknown_language_falls_back_instead_of_breaking(self):
        from stats.tasks import _group_by_language
        user = User.objects.get(username='british')
        user.profile.language = 'kl'     # klingon, no está en LANGUAGES
        user.profile.save()
        grupos = _group_by_language(['en@example.com'], 'es')
        self.assertEqual(grupos, {'es': ['en@example.com']})

    def test_each_recipient_gets_their_own_language(self):
        send_digest('month')
        self.assertEqual(len(mail.outbox), 3)
        por_destinatario = {m.to[0]: m.alternatives[0][0] for m in mail.outbox}
        self.assertIn('Últimos', por_destinatario['es@example.com'])
        self.assertIn('Last', por_destinatario['en@example.com'])
        # quien no lo tiene puesto se queda con el respaldo
        self.assertIn('Últimos', por_destinatario['sinidioma@example.com'])

    def test_registration_seeds_the_language_from_accept_language(self):
        """Sin esto el campo nace vacío para todos y no sirve de nada."""
        response = self.client.post(
            '/api/users/registration/',
            {'email': 'nuevo@example.com', 'password1': 'ContraseñaLarga123',
             'password2': 'ContraseñaLarga123'},
            format='json',
            HTTP_ACCEPT_LANGUAGE='en-GB,en;q=0.9',
        )
        self.assertIn(response.status_code, (201, 204))
        self.assertEqual(User.objects.get(email='nuevo@example.com').profile.language, 'en')

    def test_the_profile_endpoint_lets_the_user_change_it(self):
        user = User.objects.get(username='espanola')
        token = SignInToken.objects.create(user=user)
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {token.key}')
        response = self.client.patch('/api/users/profile/', {'language': 'en'}, format='json')
        self.assertEqual(response.status_code, 200)
        user.profile.refresh_from_db()
        self.assertEqual(user.profile.language, 'en')


class ProjectSerializerFieldsTests(APITestCase):
    """Los campos nuevos que el front necesita, y el que no debe poder escribir."""

    @classmethod
    def setUpTestData(cls):
        cls.creator = User.objects.create_user(username='dueño2', email='d2@example.com')
        cls.token = SignInToken.objects.create(user=cls.creator)
        cls.project = _make_project(cls.creator, 'Con campos', draft=True)

    def setUp(self):
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {self.token.key}')

    def test_the_detail_exposes_the_new_fields(self):
        data = self.client.get(f'/api/project/{self.project.id}/').data
        self.assertIn('published_at', data)
        self.assertIn('email_monthly_stats', data)
        self.assertTrue(data['email_monthly_stats'])

    def test_the_creator_can_turn_the_monthly_report_off(self):
        response = self.client.patch(f'/api/project/{self.project.id}/',
                                     {'email_monthly_stats': False}, format='json')
        self.assertEqual(response.status_code, 200)
        self.project.refresh_from_db()
        self.assertFalse(self.project.email_monthly_stats)

    def test_published_at_cannot_be_written_from_the_api(self):
        """
        Si el cliente pudiera fijarla, la serie de "proyectos publicados por mes" dejaría de
        significar nada.
        """
        self.client.patch(f'/api/project/{self.project.id}/',
                          {'published_at': '2020-01-01T00:00:00Z'}, format='json')
        self.project.refresh_from_db()
        self.assertIsNone(self.project.published_at)


class EvolutionSeriesTests(TestCase):
    """
    Las series que la de observaciones no puede dar: 200 observaciones de 40 personas y 200 de una
    sola se ven igual mirando solo el volumen.
    """

    @classmethod
    def setUpTestData(cls):
        cls.now = timezone.now().replace(day=15, hour=12)
        cls.creator = User.objects.create_user(username='serie', email='s@example.com')
        cls.otra = User.objects.create_user(username='serie2', email='s2@example.com')
        cls.project = _make_project(cls.creator, 'Serie')
        hace_dos_meses = (cls.now.replace(day=1) - timedelta(days=32)).replace(day=10)
        hace_un_mes = (cls.now.replace(day=1) - timedelta(days=1)).replace(day=10)

        # mes -2: una persona estrena
        _make_observation(cls.project, created_at=hace_dos_meses, creator=cls.creator)
        # mes -1: la misma repite y entra otra nueva, más una anónima
        _make_observation(cls.project, created_at=hace_un_mes, creator=cls.creator)
        _make_observation(cls.project, created_at=hace_un_mes, creator=cls.otra)
        _make_observation(cls.project, created_at=hace_un_mes, platform='web',
                          anonymous_id='77777777-7777-7777-7777-777777777777')

    def _serie(self):
        obs = Observation.objects.filter(field_form__project=self.project)
        desde = (self.now.replace(day=1) - timedelta(days=70)).replace(day=1)
        return metrics.contributor_timeseries(obs, desde, self.now)

    def test_distinguishes_new_from_returning(self):
        serie = {f['period']: f for f in self._serie()}
        mes_1 = sorted(serie)[-2]
        fila = serie[mes_1]
        self.assertEqual(fila['total'], 3)       # creator + otra + anónima
        self.assertEqual(fila['new'], 2)         # otra y la anónima estrenan
        self.assertEqual(fila['recurring'], 1)   # creator repite

    def test_counts_anonymous_separately_without_exposing_the_id(self):
        fila = sorted(self._serie(), key=lambda f: f['period'])[-2]
        self.assertEqual(fila['anonymous'], 1)
        self.assertEqual(fila['registered'], 2)
        self.assertNotIn('anonymous_id', fila)
        self.assertNotIn('77777777-7777-7777-7777-777777777777', str(fila))

    def test_empty_range_gives_an_empty_series(self):
        obs = Observation.objects.filter(field_form__project=self.project)
        self.assertEqual(metrics.contributor_timeseries(obs, self.now, self.now), [])
        self.assertEqual(metrics.platform_timeseries(obs, self.now, self.now), [])

    def test_platform_series_splits_mobile_and_web(self):
        obs = Observation.objects.filter(field_form__project=self.project)
        desde = (self.now.replace(day=1) - timedelta(days=70)).replace(day=1)
        serie = metrics.platform_timeseries(obs, desde, self.now)
        totales = {'mobile': sum(f['mobile'] for f in serie), 'web': sum(f['web'] for f in serie)}
        self.assertEqual(totales, {'mobile': 3, 'web': 1})

    def test_comparison_against_the_previous_window(self):
        obs = Observation.objects.filter(field_form__project=self.project)
        # Ventana de 20 días: vacía. La anterior, [-40d, -20d], cubre las 3 del mes pasado.
        desde = self.now - timedelta(days=20)
        datos = metrics.compare_periods(obs, 'created_at', desde, self.now)
        self.assertEqual(datos['value'], 0)
        self.assertEqual(datos['previous'], 3)
        self.assertEqual(datos['direction'], 'down')
        self.assertEqual(datos['delta_pct'], -100)

    def test_no_percentage_without_a_baseline(self):
        obs = Observation.objects.none()
        datos = metrics.compare_periods(obs, 'created_at', self.now - timedelta(days=30), self.now)
        self.assertIsNone(datos['delta_pct'])
        self.assertEqual(datos['direction'], 'flat')


@override_settings(CACHES=TEST_CACHES)
class EvolutionInEndpointsTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user(username='staffev', email='se@example.com', is_staff=True)
        cls.token = SignInToken.objects.create(user=cls.staff)
        cls.project = _make_project(cls.staff, 'Del staff')
        _make_observation(cls.project, created_at=timezone.now() - timedelta(days=1),
                          creator=cls.staff)

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {self.token.key}')

    def test_platform_exposes_the_platform_series_and_the_comparison(self):
        data = self.client.get(reverse('stats_platform')).data
        self.assertIn('series_by_platform', data)
        self.assertIn('comparison', data)
        for clave in ('observations', 'users', 'projects_created', 'projects_published'):
            self.assertIn(clave, data['comparison'])
            self.assertIn('delta_pct', data['comparison'][clave])

    def test_me_exposes_contributors_over_time(self):
        data = self.client.get(reverse('stats_me')).data
        self.assertIn('contributors', data['series'])
        self.assertIn('by_platform', data['series'])
        self.assertIn('observations', data['comparison'])

    def test_project_exposes_contributors_over_time(self):
        data = self.client.get(reverse('stats_project', args=[self.project.id])).data
        self.assertIn('contributors', data['series'])
        self.assertIn('by_platform', data['series'])
        self.assertIn('observations', data['comparison'])


@override_settings(CACHES=TEST_CACHES)
class CacheVersionTests(APITestCase):
    """
    La clave de caché lleva la versión del payload. Sin eso, tras desplegar un cambio de forma la
    API sigue sirviendo la antigua hasta 10 minutos y el front recibe respuestas incoherentes según
    le toque caché o no. Pasó el 2026-09-10 al añadir `comparison`.
    """

    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user(username='cachev', email='cv@example.com', is_staff=True)
        cls.token = SignInToken.objects.create(user=cls.staff)

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {self.token.key}')

    def test_the_cache_key_carries_the_payload_version(self):
        from django.core.cache import cache
        from stats.api.views import PAYLOAD_VERSION
        self.client.get(reverse('stats_platform'))
        claves = [k for k in cache._cache.keys() if 'stats_platform' in str(k)]
        self.assertTrue(claves, 'no se ha cacheado nada')
        self.assertTrue(any(f'_v{PAYLOAD_VERSION}_' in str(k) for k in claves), claves)


class StaffFlagExposureTests(APITestCase):
    """
    El front necesita saber si eres staff para enseñar u ocultar el panel de plataforma. Pero solo
    de TI: `is_staff` en el serializer de perfil se filtraría por /api/users/ y /api/users/<pk>/,
    o sea publicaría a cualquier autenticado quién administra la plataforma.
    """

    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user(username='jefa', email='j@example.com', is_staff=True)
        cls.normal = User.objects.create_user(username='rasa', email='r@example.com')
        cls.staff_token = SignInToken.objects.create(user=cls.staff)
        cls.normal_token = SignInToken.objects.create(user=cls.normal)

    def _as(self, token):
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {token.key}')

    def test_the_who_am_i_endpoint_says_whether_you_are_staff(self):
        for token, esperado in ((self.staff_token, True), (self.normal_token, False)):
            self._as(token)
            response = self.client.get('/api/users/authentication/user/')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data['is_staff'], esperado)

    def test_is_staff_cannot_be_written(self):
        self._as(self.normal_token)
        self.client.patch('/api/users/authentication/user/', {'is_staff': True}, format='json')
        self.normal.refresh_from_db()
        self.assertFalse(self.normal.is_staff)

    def test_the_user_list_does_not_reveal_who_is_staff(self):
        """Saber quién administra la plataforma es elegir a quién atacar."""
        self._as(self.normal_token)
        cuerpo = self.client.get('/api/users/list/').content.decode()
        self.assertNotIn('is_staff', cuerpo)
        cuerpo = self.client.get(f'/api/users/{self.staff.id}/').content.decode()
        self.assertNotIn('is_staff', cuerpo)

    def test_the_profile_endpoint_does_not_leak_it_either(self):
        self._as(self.staff_token)
        self.assertNotIn('is_staff', self.client.get('/api/users/profile/').content.decode())
