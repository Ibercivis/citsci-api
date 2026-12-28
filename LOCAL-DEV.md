# Running Geonity locally

The API, the web app and the admin panel on a laptop, with a small sample of data and
**nothing copied from production**.

Everything here is additive: a `Dockerfile` and a `compose.yaml` that start the stack, and the
dataset — one management command, `project/management/commands/seed_local.py`, and the public
snapshot it plants. Three settings became readable from the environment — `ALLOWED_HOSTS`,
`EMAIL_BACKEND` and `EMAIL_HOST`; without those variables they are what they already were in
production.

## Why there is no production data in here

The only personal data this application holds lives in three tables — `auth_user`,
`account_emailaddress` and `users_profile`. Projects, field forms, observations, their photographs
and the administrative columns carry nothing about anybody.

That split is what makes a production extract unnecessary rather than merely undesirable:

- **The realistic half can be rebuilt from a public source.** An observation in Geonity is a
  species, a place and a moment, and all three are published as open data. The sample uses real
  GBIF occurrence records — real species, at the coordinates and on the dates they were really
  recorded, in the Ebro valley and across Spain.
- **The half that would have carried personal data is the half that is cheapest to invent.**
  Accounts exist here only as actors: somebody has to own a project and somebody has to have
  contributed, or every screen is empty. Any six made-up people do that as well as six real ones.

So there is nothing to anonymise, because nothing personal is copied in the first place. GDPR does
not come into it.

**The observer's name is never fetched.** A GBIF record also names whoever made the observation —
`recordedBy`, `identifiedBy`, `rightsHolder`, an iNaturalist nickname. `local_dev/fetch_gbif_sample.py`
keeps an allow-list of fields and an assertion that none of those is in it, so the personal fields
are dropped at fetch time and never reach this repository or a local database. The query also asks
GBIF for `license=CC0_1_0` only, so every record in the snapshot is in the public domain.

## What you need

Docker. Node 20+ only if you also want the web app or the admin panel.

## Start it

```sh
docker compose up -d --build
docker compose exec citsci-api python manage.py seed_local
```

That is the whole API: PostgreSQL with PostGIS, Redis, a mail catcher, the API, the `django-rq`
worker and the scheduler. Migrations run on start.

- API docs: <http://localhost:8000/api/docs/>
- Django admin: <http://localhost:8000/admin/>
- Inbox: <http://localhost:8027/>

**Mail goes to the inbox, not out of the machine**, so no SES credentials are needed. `mailpit`
catches it, as it does in the other Ibercivis local environments; set `MAIL_UI_PORT` if 8027 is
taken. Reading it from a log would not do: some mail is sent inline by a view and the rest by the
`rq` worker, so the output would split between two containers, and a confirmation link printed into
a log is gone the moment the container restarts.

## What the sample contains

`seed_local` creates, by default, 4 projects, 6 accounts and 60 observations:

| | |
|---|---|
| **Projects** | *Aves del valle del Ebro* (points on the map, anonymous QR contribution on), *Mariposas y polillas de España* (`fuzzy`, so its map aggregates into H3 cells), *Flora de ribera del Gállego* (published, no observations — the empty states, and something for "Discover projects" to offer), *Anfibios en balsas de riego* (draft). |
| **Observations** | Real GBIF records: species, coordinates and dates as recorded. Every fifth one in the bird project is an anonymous QR contribution with no account behind it. |
| **Field forms** | Between them they use every answer type the screens render: `CHOICE` with `allow_other`, `MCHOICE`, `NUMBER`, `DATE`, `STRING` and `IMAGE`. |
| **Photographs** | Drawn by the command, and they say so on the image. This is the one part that cannot come from a public source: a real species photograph belongs to whoever took it. |
| **People** | One superuser, one staff account that owns everything, four volunteers with profiles, countries and memberships. All invented. |
| **The rest** | One invented organization, administrative columns (`validated`, `status`) with values filled in, likes, memberships, and a project status history. |

Options:

```sh
python manage.py seed_local --observations 120   # up to what the snapshot holds
python manage.py seed_local --no-images          # rows only, no drawn photographs
python manage.py seed_local --dates real         # see below
python manage.py seed_local --reset              # remove what a previous run created
```

Re-running it is safe. It rewrites the projects and their observations in place and leaves
everything else alone; `--reset` deletes the invented accounts, which cascades to the rest.

### About the dates

GBIF publishes with a lag of some weeks, so its newest record is about a month old however recent a
window you ask for. By default `seed_local` slides the whole set forward as a block, keeping the
real intervals between observations, so the newest lands today and the screens that count "this
month" or list recent activity have something to show. `--dates real` keeps GBIF's own dates
instead, at the price of a home page that says the last contribution was weeks ago.

### Refreshing the snapshot

`local_dev/gbif_sample.json` is committed, so seeding never touches the network. It goes stale
slowly — the dates are real, so they age. To rebuild it:

```sh
python3 local_dev/fetch_gbif_sample.py            # last 150 days, both themes
python3 local_dev/fetch_gbif_sample.py --days 60
```

## Accounts

Every account's password is `devpass12345` (`--password` changes it). The addresses are on the
reserved `.invalid` domain, so none of them can reach a mailbox.

| Account | Role |
|---|---|
| `admin@geonity.invalid` | superuser, for `/admin/` |
| `rosa@geonity.invalid` | staff; creates and administers all four projects and the organization |
| `ada@`, `bruno@`, `chiara@`, `dani@geonity.invalid` | volunteers with observations and profiles |

`ACCOUNT_EMAIL_VERIFICATION` stays `'mandatory'` as in production, so the seeded accounts are given
confirmed `EmailAddress` rows and can sign in at once. Each also gets an API token, which is what
the API authenticates with. Every sign-in is answered with a token of its own, and signing out
deletes only that one. Staff can also delete one, such as a lost phone's, on the person's page in the
Django admin.

An account registered by hand through `POST /api/users/registration/` is not confirmed, and that is
what the inbox is for: the activation mail arrives there, and the link opens a page with a button
rather than activating on its own — `ActivateAccountView` does that deliberately, so a link-preview
bot cannot confirm somebody's account.

## Signing in with an Ibercivis account

The Ibercivis citizen science sites share one sign-in service, reached over OpenID Connect; why,
and the service itself, live in
[`Ibercivis/citsci-federation`](https://github.com/Ibercivis/citsci-federation). Here it is a
second way in, next to the email and password, and it is off unless these are set:

| Variable | |
|---|---|
| `IBERCIVIS_ACCOUNT_ISSUER` | The service's issuer URL. Without it the provider is not declared and `POST /api/users/auth/ibercivis/` answers 404. |
| `IBERCIVIS_ACCOUNT_CLIENT_ID`, `IBERCIVIS_ACCOUNT_CLIENT_SECRET` | This API's client at the service. |
| `IBERCIVIS_ACCOUNT_REDIRECT_URI` | The web app's callback page, `<web app>/auth/ibercivis/callback`. |
| `IBERCIVIS_ACCOUNT_MOBILE_REDIRECT_URI` | The mobile app's callback, a custom scheme on its own name: `es.ibercivis.geonity:/oauth2redirect`. Unset where there is no mobile app to serve. |
| `IBERCIVIS_ACCOUNT_ADMIN_PANEL_REDIRECT_URI` | The admin panel's callback page, `<admin panel>/auth/ibercivis/callback`. Unset where there is no admin panel to serve. |
| `IBERCIVIS_ACCOUNT_ONLY` | Off by default. "An account that already exists" below says what `True` does. |

The web app sends the person to the service and comes back to its callback page with an
authorization code. It posts that code, with the PKCE verifier it kept, to
`POST /api/users/auth/ibercivis/`. The API redeems it with its own secret, checks the ID token's
signature against the service's published keys, and answers with the same `{key}` a password
sign-in answers with. `/api/users/authentication/user/` then shows `ibercivis_account_id`.

**The mobile app does the same thing at a different callback.** It opens the service in the system
browser and is handed the code back at its own scheme, then posts `code`, `code_verifier` and
`redirect_uri` to the same endpoint. The secret and the ID token stay on this side; the app reads
neither. The app has no copy of the service's address. It reads the issuer and the client id from
`app_sign_in` in the sign-in options, which is null while `IBERCIVIS_ACCOUNT_MOBILE_REDIRECT_URI`
is empty. If it is null and `IBERCIVIS_ACCOUNT_ONLY` is on, nobody can sign in from the app.

So the callback a sign-in was issued to is **named by whoever posts and checked against the two
variables above** — a `redirect_uri` outside them is refused with 400 before the code is redeemed.
A request that names none is read as the web app's, which posts none and keeps posting none, so
nothing about the web app or the admin panel changes. No request can choose an address this
deployment does not serve.

**Signing out of the web app signs out at the service too.** Each Ibercivis sign-in in the web
app keeps the service's sign-out address, with that sign-in's ID token in it, against the token it
answers with. `POST /api/users/authentication/logout/` with that token deletes it as before and
answers with the address in `ibercivis_sign_out_url`. The web app goes there, and the service sends
it back to its home page without asking. The next Ibercivis sign-in in that browser asks for the
password again. The mobile app and the admin panel keep their own tokens and stay signed in.

What an account created this way is:

- No usable password, not staff, not superuser.
- Keyed by the identifier the service sends, and nothing about how the person signed in there —
  with Google, with ORCID, with a password held by the service — is stored.
- **Never a second account at an address an account here already holds.** That arrival is refused,
  or offered the link to that account; the next section says which.

### An account that already exists

With `IBERCIVIS_ACCOUNT_ONLY` off, an arrival at an address an account here already holds is
refused with 400 under `email`, and that account keeps signing in as before. The message says to
sign in with the password instead.

On, the sign-in answers **202** with `{link_ticket, email, wording}` and no token. The web app and
the mobile app show a step asking whether to link the Ibercivis account to that account. Accepting
posts `{link_ticket, wording}` to `POST /api/users/auth/ibercivis/link/`, which links the two and
answers with the usual `{key}`. Later Ibercivis sign-ins land on the account without asking. Declining posts
nothing, so nothing is written. The account keeps its projects, observations, memberships and
profile, because none of them is moved: the Ibercivis account is attached to the account that
already owns them.

The link is offered only when exactly one account holds the address, compared without regard to
letter case, in both `auth_user` and allauth's `account_emailaddress`, and the ID token says the
service confirmed it (`email_verified`). That account must be active, must have confirmed the
address, and must not already have an Ibercivis account. Otherwise the arrival is refused under
`email`, as with the setting off. Its message then gives info@ibercivis.es to ask for a review
instead of a password: the setting goes on when the password sign-in closes. Every condition is
checked again when the answer arrives. An offer lasts five minutes and links once. It is encrypted
with a key derived from `SECRET_KEY`.

The offer's `wording` is the step's text in the request's language: `version`, `title`, `body`,
`terms`, `decline_note`, `accept` and `decline`. Both clients show it as it comes and add the links
to the terms of use and the privacy policy. The text lives here, in `users/account_link.py`, because
a mobile app already installed cannot be given a new one. Accepting sends back `wording.version`;
an answer naming another version than the offer carried is refused. `IbercivisAccountLink` records
that version and when. Changing the text means changing `WORDING_VERSION` beside it. **The text is
a placeholder** until the wording shared by the Ibercivis sites is agreed.

`users/test_mobile_app_contract.py` holds what the mobile app reads from these answers. A build in
the stores cannot be updated, so nothing it checks is removed or renamed.

**`IBERCIVIS_ACCOUNT_ONLY` makes an Ibercivis account the only way into this site.** On, it turns
on the link above, and it closes every other way into this site. `users/ibercivis_account_only.py`
lists each route it closes. Off, each one works as it did, and no password hash is touched.

- The password sign-in, the Google sign-in, confirming an address, following a reset link and
  changing a password answer 403 with the code `ibercivis_account_only`. So do allauth's pages
  under `/accounts/`, among them `/accounts/email/`, which changes the address.
- Registration and the request for a password reset answer 400 with `{"detail": <notice>}` and
  nothing else. A mobile build already installed shows every value of that answer to its user, so
  the notice tells them to update the app.
- `GET /api/users/authentication/sign-in-options/` answers `ibercivis_account_only: true`,
  without a session. The clients read it to choose which forms to show. The mobile app reads
  `app_sign_in` there too, with the setting on or off. "Who am I",
  `/api/users/authentication/user/`, answers the same field to a signed-in account.
- In the Django admin, the address is read-only on the user form and on allauth's email addresses.
  Staff cannot add an address or mark one confirmed.
- Each Ibercivis sign-in copies the address in the ID token onto the account. It changes nothing,
  and writes a warning to the `geonity` log, when another account has that address in any letter
  case, or when the ID token does not say that the service confirmed it.
- The web app's profile page shows the address read-only, with a link to the Ibercivis account.

The setting refuses to start without `IBERCIVIS_ACCOUNT_ISSUER`, because nobody could sign in.
CitSciSort and OpenRed use the same name for the same purpose.

**Staff reach the Django admin with a link from the server**, for the reason
`users/admin_sign_in_link.py` gives:

```sh
docker compose exec citsci-api python manage.py admin_sign_in_link <address or username>
```

**Ending every sign-in** is a separate step: `manage.py end_every_sign_in` deletes every API token,
every session and every stored confirmation link. It refuses to run while the setting is off,
because everyone it signs out could sign straight back in with a password.

**Leave the setting off outside local testing.** Nobody turns it on in production before the day
the Ibercivis sites close their own sign-ins together. Until then, registration stays open on the
API: the mobile app's sign-up screen and its Google button post there. Turning the setting off again
reopens every way in and stops new links. An account already linked keeps signing in through
Ibercivis.

To try it locally, sign in with an Ibercivis account at the address of a seeded account. The seeded
accounts have confirmed addresses.

The admin panel signs in with an Ibercivis account at its own callback page. The API accepts that
page only when `IBERCIVIS_ACCOUNT_ADMIN_PANEL_REDIRECT_URI` names it. If the variable is unset and
the setting is on, nobody can sign in to the admin panel.

`compose.yaml` here sets none of these: started on its own, the API has no service to reach. The
stack in `Ibercivis/citsci-federation` that runs it next to the service sets all of them.

### The oldest build of the mobile app

Set `MINIMUM_APP_BUILD` to stop older builds of the app at launch, with a message to update.
`users/minimum_app_build.py` says how a build compares itself, and what a launch without an answer
does. The message opens the app's page in the store. Builds published before this check never ask,
so the setting does not stop them.

What those builds get instead is in `users/older_app_builds.py`:

- `OLDER_APP_BUILDS_NOTICE=True` puts a notice to update above the projects they list. Turn it on
  when the new release can be downloaded from both stores, and not before: the notice links there.
- `IBERCIVIS_ACCOUNT_ONLY=True` sends that notice and no real project, whatever the first setting
  says. The app still shows the projects that its user downloaded for offline use.

To see what they get, send what they send:

```sh
curl -H 'User-Agent: Dart/3.10 (dart:io)' -H 'Accept-Language: en' http://localhost:8000/api/project/0/
```

## The test suite

```sh
docker compose build citsci-api
docker compose run --rm citsci-api python manage.py test
```

`.github/workflows/tests.yml` runs the same suite on every pull request into `federation` or `main`. To run
one module, add its name to the command: `test users.test_mobile_app_contract`.

The suite needs three things, and `compose.yaml` gives all of them:

- **PostGIS.** The observations have a point on the map, so SQLite is not enough. The tests create
  their own databases and delete them at the end. They do not touch the sample data.
- **Redis.** Some tests put a job in the queue. They use database 15, which no worker reads.
- **The variables that `settings.py` reads without a default**, such as `BASE_URL` and `FROM_EMAIL`.
  Without them, `manage.py` does not start.

It does not need the internet.

`--parallel` makes the suite faster, but use it only while every test passes. When a test fails,
Django needs the package `tblib` to show the error, and `requirements.txt` does not have it.

## The web app and the admin panel

They live in [`Ibercivis/Geonity`](https://github.com/Ibercivis/Geonity), branch `federation`. See
`LOCAL-DEV.md` there; the short version is that both are started with `npm run dev` and both must
reach this API **through their dev server's proxy**, because the API sends no CORS headers and the
browser would block a direct call to `http://localhost:8000` from another origin.

## Known issues, found while setting this up

These are pre-existing, reproduce without any of this tooling, and none of them is fixed here.

1. **The API sends no CORS headers.** `django-cors-headers` is not installed and no middleware adds
   them, so every browser client has to be same-origin with the API or go through a proxy. In
   production the reverse proxy is what makes `geonity.ibercivis.es` and
   `geonity-backend.ibercivis.es` work together; locally, the Vite proxy does the same job.

2. **`POST /api/observations/` returns 500 on a malformed `geoposition`.** The string goes to
   GEOS unguarded, and `ValueError: String input unrecognized as WKT EWKT, and HEXEWKB` escapes as a
   500 instead of a 400. A well-formed `POINT (lon lat)` works; `SRID=4326;POINT (...)` does not,
   although that is the form the API itself returns when reading.

3. **`create_test_project.py` in the repository root** writes 40,000 observations to whatever
   database the settings point at, and looks up a specific real user by email address. It has no
   guard on `DEBUG` and no guard on the host. `seed_local` refuses to run with `DEBUG=False`, and
   refuses a database that holds accounts it did not create unless given `--force`.

4. **Deprecated allauth settings.** `ACCOUNT_AUTHENTICATION_METHOD`, `ACCOUNT_EMAIL_REQUIRED` and
   `ACCOUNT_USERNAME_REQUIRED` print a deprecation warning on every management command. Harmless
   today; they are removed in a future allauth.

## Limits of the local instance

- **Maps need a Mapbox token.** Every screen works without one except the maps themselves, which
  stay blank (the admin panel says so in words). Any token from a free Mapbox account, in
  `VITE_MAPBOX_TOKEN`, fixes it. Nothing in this repository needs one.
- **The mobile client was not exercised.** See `LOCAL-DEV.md` in the Geonity repository for what it
  would take.
- **Re-seeding changes the primary keys**, so `/projects/7` becomes `/projects/11` after a
  `--reset`. The command prints the new ones.
- **Media files are not cleaned up.** `--reset` deletes rows and leaves `media/` alone, so drawn
  photographs from earlier runs accumulate there. `media/` is gitignored; delete it by hand.
