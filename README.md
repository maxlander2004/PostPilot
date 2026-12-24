# PostPilot

PostPilot is a multi-client social media manager for short vertical videos. It works for **any** niche or topic.

For each client, PostPilot can:

- Find trends for the client's niche (Google Trends, Reddit, YouTube, plus evergreen ideas).
- Pick free music (Jamendo when a key is set, otherwise a built-in beat and free-library search picks).
- Make a real vertical video (1080x1920, 15-30 seconds, MP4 with H.264 video and AAC audio) with
  beat-matched cuts, a title card, captions, and a free sample clip or an uploaded clip.
- Write per-platform copy and hashtags for TikTok, Instagram and YouTube.
- Schedule posts. A background loop marks a scheduled post as **due** when its time comes.
- Publish to TikTok, Instagram or YouTube when an account is connected. If no account is connected,
  the post goes to the **Ready to post** tray instead, where you can download the video.
- Show a results page per client (counts by status, views/likes/comments when stats are connected).
- Bill monthly in NGN and USD with Paystack. Without keys it runs in test mode.

All paid checks are on the server. A locked account gets HTTP 402 and a paywall on the page.

## Quick start

```bash
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 3000
```

Open <http://localhost:3000> for the landing page, or <http://localhost:3000/app> for the app.

- Data is stored in `./data` by default. Set `DATA_DIR` to use another folder (SQLite database `postpilot.db`, media, thumbnails, uploads, generated `master_code.txt`).
- Set `DATABASE_URL` to a Postgres URL (for example free Neon) to store all tables in Postgres instead of SQLite. Leave it empty to keep SQLite. Video and thumbnail files still stay in `DATA_DIR`.
- No system ffmpeg is needed: PostPilot uses system `ffmpeg` if found, otherwise the bundled
  binary from `imageio-ffmpeg`. You can also set `FFMPEG_BIN`.
- Copy `.env.example` to `.env` and fill in what you have. You can also paste credentials in the
  app under **Settings** (owner account only). Environment variables win over saved values.

### Owner account and backup code

- New accounts always start on the free preview. Signing up does not make an account owner.
- Only the secret **master code** grants owner access: enter it in the app under **Settings →
  Master code** (or `POST /api/settings/master-code`). That account then has owner access
  (unlimited, never billed) and can open server settings.
- Set `MASTER_CODE` in the environment, or let PostPilot generate one at first start. A generated
  code is saved to `data/master_code.txt` and is **never printed in the server log**. Keep a copy
  somewhere safe.
- Accounts that already had the owner flag keep it. There is no email-based owner rule.
- Login and master code attempts are rate-limited per account and IP (login: 10 tries per 15
  minutes; master code: 5 tries per 15 minutes).

### Social token encryption

- Social platform tokens (YouTube, Instagram, TikTok) are encrypted in the database with a Fernet
  key from `TOKEN_ENCRYPTION_KEY`. Generate a key with:
  `python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
- Plain-text tokens saved before this change are encrypted once at startup when the key is set.
- Without `TOKEN_ENCRYPTION_KEY`, saving a social token is refused with a clear message.
- Server-wide tokens are used only for the owner account. Other users can still add their own
  tokens per client in the client editor.

### Music URL safety

The music URL field accepts only public `http://` or `https://` addresses. Links to localhost,
private networks and cloud metadata addresses are blocked, including after redirects.

### Test mode

When `PAYSTACK_SECRET_KEY` is empty, billing is in labelled **test mode** and no money moves. The
**Simulate payment** button (and `POST /api/billing/simulate`) works only when
`POSTPILOT_DEV_MODE=1` is also set (local development). On the live server leave
`POSTPILOT_DEV_MODE` unset or `0`. When a Paystack secret key is present, test mode is off and the
simulate endpoint refuses to work.

### Cancelled subscriptions

When Paystack sends `subscription.disable` or `subscription.notcreate`, the account keeps access
until `plan_expires_at`. After that date it is locked.

## Deploy on Render

This repo has a `Dockerfile` and a `render.yaml` Blueprint. The Docker image installs
Python 3.12, the requirements, and ffmpeg, then starts the app with:

```sh
uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}
```

Render sets `PORT`, so the app listens on the right port.

1. In the Render dashboard, click **New → Blueprint**.
2. Pick the GitHub repo `maxlander2004/PostPilot` and click **Apply**.
3. Render creates the free web service `postpilot` from `render.yaml`. The first build takes a few
   minutes (Docker image + ffmpeg).
4. Open the service URL and sign up. Then set `MASTER_CODE` and enter it in the app under
   **Settings → Master code** to make your account the owner.
5. Set the secret keys in **Environment** (or let the Blueprint ask for them on Apply):
   `TOKEN_ENCRYPTION_KEY`, `POSTPILOT_PUBLIC_URL` (your service URL, `https://….onrender.com`),
   `PAYSTACK_SECRET_KEY`, `PAYSTACK_PUBLIC_KEY`, `PAYSTACK_PLAN_NGN`, `PAYSTACK_PLAN_USD`, and
   `MASTER_CODE`. Keep `POSTPILOT_DEV_MODE=0`.
6. Paystack webhook URL: `https://YOUR-SERVICE.onrender.com/api/billing/webhook`.

No Blueprint? Use **New → Web Service**, pick the repo, set **Runtime** to Docker, and Render
reads the `Dockerfile`. Set the same env vars by hand (see the table below).

### Data on Render (important)

Render free web services lose their local disk on every restart and deploy, and a free service
sleeps after about 15 minutes with no traffic. Without an external database, PostPilot keeps
accounts, clients, posts, payments, Settings-page keys and the master code in SQLite inside
`DATA_DIR` (the Blueprint sets `DATA_DIR=/var/data`), so all of that is lost on the next restart.

- **Free and durable: Neon Postgres.** Set the `DATABASE_URL` env var in Render to a free Neon
  Postgres connection string (steps below). All tables then live in Postgres, so they survive
  restarts, deploys and sleep. Leave `DATABASE_URL` empty to use SQLite.
- **Video files:** Postgres stores only the database rows. Rendered videos and thumbnails are
  files in `DATA_DIR`; on the free plan those files are lost on restart. The post row stays,
  but the player and download link show "file missing". Make the video again to fix it.
- **Keep files too (paid):** add a Render Disk with mount path `/var/data`, or uncomment the
  `disk:` block in `render.yaml`. No code change is needed because the app reads
  `DATA_DIR=/var/data`. If you change the mount path, change `DATA_DIR` to the same path.

### Create a free Neon Postgres database

1. Go to <https://neon.com> (Neon Console) and sign up for the free plan.
2. Click **New Project**. Name it `postpilot`. Pick a region near your Render region
   (Render `frankfurt` pairs well with AWS `eu-central-1`).
3. On the project page, open **Connect** (or **Connection Details**). Keep **Pooled
   connection** on, and copy the full connection string. It looks like:
   `postgresql://user:password@ep-xxx-pooler.eu-central-1.aws.neon.tech/neondb?sslmode=require`
4. Open the Render dashboard → your `postpilot` service → **Environment** → **Add Environment
   Variable**. Key: `DATABASE_URL`. Value: paste the Neon connection string. Click **Save**.
   Render redeploys the service automatically.
5. On the fresh database, sign up again, then enter `MASTER_CODE` under **Settings → Master
   code** to make that account the owner. Old data from the SQLite database does not move over by
   itself.
6. Add your keys as Render env vars (preferred, see below), or again in the Settings page.
7. Check the **Logs** for the line `Database backend: postgres` at startup.

You can also set the same `DATABASE_URL` in a local `.env` file to test Postgres before Render.

### Env vars beat the Settings page

At startup PostPilot loads env vars first, then the database. Every secret read checks the env
var before the Settings page value, so `PAYSTACK_SECRET_KEY`, `PAYSTACK_PUBLIC_KEY`,
`YOUTUBE_API_KEY` and the rest work on a brand-new empty database and take priority over saved
Settings-page values. The Settings page still works for keys you do not set in the environment
and shows which source is active. `MASTER_CODE` from env also wins over the stored master code.

## What the owner must create to go live

Create these accounts and apps. Put the values in the app **Settings** page (owner only) or in
the environment. Never commit real keys.

### 1. Paystack (payments in NGN and USD)

1. Create a Paystack account for the business name **PostPilot** and complete business
   verification.
2. Developers → API Keys: copy the **Secret key** (`sk_live_…` or `sk_test_…`) and the
   **Public key** (`pk_…`).
3. Subscriptions → Plans: create a monthly plan in **NGN** (default price 5,000) and, if
   enabled on your account, a monthly plan in **USD** (default price 5). Copy each plan code
   (`PLN_…`).
4. Settings → API Keys & Webhooks: set the webhook URL to `https://YOUR-DOMAIN/api/billing/webhook`.
5. Keys to supply: `PAYSTACK_SECRET_KEY`, `PAYSTACK_PUBLIC_KEY`, `PAYSTACK_PLAN_NGN`,
   `PAYSTACK_PLAN_USD` (optional: `PRICE_NGN`, `PRICE_USD`).
6. Set `POSTPILOT_PUBLIC_URL` to your HTTPS URL and `POSTPILOT_SECURE_COOKIES=1` on HTTPS.

Paystack verifies payments in two ways: the return page calls `/api/billing/verify`, and the
webhook (`x-paystack-signature`, HMAC-SHA512) activates the plan. Activation is safe to repeat.

### 2. Google / YouTube (uploads and optional trends)

1. Go to Google Cloud Console, create a project, and enable **YouTube Data API v3**.
2. Create an **API key** for trending videos (optional): `YOUTUBE_API_KEY`.
3. Create an **OAuth client** (Web application) and add your redirect URL. Copy the client ID
   and secret: `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`.
4. Use OAuth with scope `https://www.googleapis.com/auth/youtube.upload` to get an access token
   for the channel, and refresh it when it expires (`YOUTUBE_ACCESS_TOKEN`, or per client in the
   client editor).
5. Google may ask for an audit before uploads from unverified apps are public. Until then,
   uploads can be limited to private.

### 3. Meta / Instagram (Reels)

1. Create a **Meta developer app** at developers.facebook.com (type: Business).
2. Add the **Instagram Graph API** product. You need an Instagram **professional (business)**
   account linked to a Facebook Page.
3. Get the Instagram business account ID and a **long-lived access token** with permissions
   `instagram_basic`, `instagram_content_publish`, `instagram_manage_insights`, and
   `pages_show_list` / `pages_read_engagement`.
4. Keys to supply: `META_APP_ID`, `META_APP_SECRET`, `INSTAGRAM_USER_ID`,
   `INSTAGRAM_ACCESS_TOKEN` (or per client in the client editor).
5. Instagram fetches the video from a public URL, so `POSTPILOT_PUBLIC_URL` must be a public
   HTTPS address. Meta app review is needed before publishing for accounts outside your app's
   test users.

### 4. TikTok (direct posts)

1. Go to developers.tiktok.com, create an app, and add the **Content Posting API** product.
2. Request the `video.publish` scope and submit the app for review.
3. Get the client key and client secret: `TIKTOK_CLIENT_KEY`, `TIKTOK_CLIENT_SECRET`.
4. Run the TikTok login flow for the target account to get an **access token** and **open ID**:
   `TIKTOK_ACCESS_TOKEN`, `TIKTOK_OPEN_ID` (or per client in the client editor).
5. Until the app is approved, TikTok keeps posts private or in review.

### Optional keys

- `AI_API_KEY` (+ `AI_BASE_URL`, `AI_MODEL`): use an OpenAI-compatible model for the copywriter.
  Without it, a plain template copywriter writes the captions.
- `GROQ_API_KEY`: optional Groq fallback for the AI script writer (free tier).
- `PEXELS_API_KEY`: optional Pexels stock footage (feature stays off without a key).

### Paddle (GBP / EUR, later)

`billing.py` has a `PaddleProvider` placeholder next to `PaystackProvider`. To add Paddle later,
implement its checkout, verify and webhook calls there and add a currency option in the pricing
page. The billing fields `PADDLE_API_KEY` and `PADDLE_WEBHOOK_SECRET` already exist.

## Environment variables

| Variable | What it does |
| --- | --- |
| `TOKEN_ENCRYPTION_KEY` | Fernet key that encrypts stored social tokens. Generate one with the command in the section above. Never commit it. |
| `POSTPILOT_DEV_MODE` | Set to `1` only for local testing. Allows simulated payments when Paystack keys are empty. Keep `0` on the live server. |
| `POSTPILOT_PUBLIC_URL` | Public HTTPS URL of the app. Needed for Instagram video fetch. |
| `POSTPILOT_SECURE_COOKIES` | Set to `1` when served over HTTPS. |
| `DATABASE_URL` | Optional Postgres connection string (for example free Neon). Empty = SQLite in `DATA_DIR`. On Render paste the Neon URL here to keep all database tables across restarts. |
| `DATA_DIR` | Data folder: SQLite DB (when `DATABASE_URL` is empty), media, uploads, `master_code.txt`. Default `./data`. On Render set `/var/data`. `POSTPILOT_DATA_DIR` still works as an alias. |
| `MASTER_CODE` | Master code. Entering it makes an account the owner. Generated and saved to `data/master_code.txt` if empty (never logged). |
| `PAYSTACK_SECRET_KEY` | Paystack secret key. Empty = test mode. |
| `PAYSTACK_PUBLIC_KEY` | Paystack public key. |
| `PAYSTACK_PLAN_NGN`, `PAYSTACK_PLAN_USD` | Monthly Paystack plan codes (optional). |
| `PRICE_NGN`, `PRICE_USD` | Optional monthly price overrides. Built-in defaults are 5000 and 5, set in one place: `billing.py` `DEFAULT_PRICES`. |
| `AI_API_KEY`, `AI_BASE_URL`, `AI_MODEL` | Optional AI copywriter. |
| `JAMENDO_CLIENT_ID` | Optional free music source. |
| `YOUTUBE_API_KEY`, `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_ACCESS_TOKEN` | YouTube trends and uploads. |
| `META_APP_ID`, `META_APP_SECRET`, `INSTAGRAM_USER_ID`, `INSTAGRAM_ACCESS_TOKEN` | Instagram Reels. |
| `TIKTOK_CLIENT_KEY`, `TIKTOK_CLIENT_SECRET`, `TIKTOK_ACCESS_TOKEN`, `TIKTOK_OPEN_ID` | TikTok posts. |
| `PADDLE_API_KEY`, `PADDLE_WEBHOOK_SECRET` | Reserved for Paddle (not active yet). |
| `FFMPEG_BIN` | Path to ffmpeg if you want to choose it yourself. |

## Using the app

1. **Landing page** (`/`): features, pricing (NGN and USD monthly), test-mode note, sign-up link.
2. **Sign up / log in** (`/app`). New accounts start on the free preview. Enter the master code
   in Settings to make your account the owner.
3. **Clients**: add a client with name, description, niche, brand voice, posting times, timezone,
   country and platforms. Paid users can add, edit and delete clients.
4. **Trends**: open a client and press **Find trends**. You get sources, why each trend is
   rising, a video idea and a music pick.
5. **Maker**: choose a trend, edit the title and caption, pick a source (free sample clip or your
   own upload), length (15-30s), music (auto, generated beat, or a music URL) and beat cuts.
   PostPilot writes copy for all three platforms if you did not already write it.
6. **Posts**: view the video, copy, schedule a time, **Publish now**, **Mark as posted**, or
   download the MP4.
7. **Ready to post tray**: posts that could not be published automatically (no connected account,
   or the platform refused) wait here with the video and copy for manual posting.
8. **Results** (inside a client): status counts and stats. **Refresh stats** pulls views, likes
   and comments for published posts when the platform token allows it.
9. **Settings** (owner only): server credentials, prices and the master code box. Secret values
   are masked. Enter `-` to clear a saved value.
10. **Pricing**: shows the active plan, prices, test mode, **Simulate payment** (local dev mode
    only), and Paystack checkout when keys are set.

## Files

```
main.py            FastAPI app: pages, all /api routes, paywall checks, scheduler
db.py              SQLite/Postgres adapter, schema, data folders, server-side settings, master code, rate limits
crypto.py          Fernet encryption for stored social tokens + one-time plaintext migration
net.py             URL safety check that blocks internal/private addresses
auth.py            Password hashing, sessions, plan labels
billing.py         Paystack provider, Paddle placeholder, verify and webhook handling
trends.py          Trends from Google/Reddit/YouTube + curated ideas + music picks
copywriter.py      Per-platform copy: template, or AI when a key is set
maker.py           ffmpeg video maker, title/caption overlays, beat generator
social.py          YouTube, Instagram and TikTok adapters, publish, stats
static/landing.html  Landing page (Jinja2)
static/app.html      App shell
static/app.js        App logic (hash router, no build step)
static/styles.css    Mobile-first styles
static/img/          Logo and icons (logo.jpg, logo.png, icon-192.png, icon-512.png,
                     favicon.png, favicon-32.png)
  static/samples/      (no bundled clip; sample is generated locally)
static/manifest.webmanifest  Web app manifest (add to home screen)
requirements.txt   Python packages
Dockerfile         Container image for Render (Python, requirements, ffmpeg, $PORT)
render.yaml        Render Blueprint (web service, env vars, optional disk)
.dockerignore      Files kept out of the Docker image
.env.example       Environment variable template
screenshots/       Screenshots from the browser check (landing, app pages)
tests/             pytest tests for security rules (run on SQLite and Postgres)
```

## What was tested

An end-to-end script ran against a fresh database with the server on port 3000: 45 checks passed,
0 failed. It covered sign-up, owner rules, locked account blocks (402), simulate payment unlock,
client add/edit and scoping, trends and caching, copywriter, making an 18s video with the sample
clip and a 15s video with an uploaded clip, publish fallback to the tray, tray download, schedule
and due marking, mark as posted, results counts, master code, settings masking and clearing, the
landing page, webhook handling in test mode, and logout.

The video probes as 1080x1920, H.264 + AAC, 18.0s, with audio. A frame check showed the title
card and the caption overlay render correctly.

A browser check on the preview URL opened the landing page, logged in as owner, paid user and
locked user, and viewed the clients list, client trends, maker, posts and results, tray and
pricing pages. Screenshots are in `screenshots/`. The test database was deleted after the run, so
the current `data/` folder is fresh: the first account that signs up becomes the owner.

The same flow also ran against a local Postgres 16 server (started with `pgserver`, not Neon) on a
fresh database: 86 checks passed across SQLite and Postgres, 0 failed. It covered every table
(users, sessions, clients, posts, payments, app_settings, trend_cache), the Settings-page keys
and master code stored in Postgres, a restart with the same database (data survives), and env
keys winning over Settings-page values on both a populated and a fresh database.

Phase 1 security tests are in `tests/` (`pytest tests`). They cover owner rules (signup is
never owner; master code grants owner; owner flag kept), login and master code rate limits,
master code not logged, simulate payment only in dev mode, cancelled subscriptions keep access
until `plan_expires_at`, owner-only server tokens, token encryption and one-time migration,
missing-key refusal, and music URL blocking for internal addresses. They passed on SQLite and on
a local Postgres 16 server (12 passed each).

Known limits in this build:

- Not tested against a real Neon database: Neon requires TLS and uses a pooled host. The local
  Postgres test used a Unix socket without TLS. The same `psycopg` driver and URL format are used.
- No migration of old SQLite rows into Postgres. A Neon database starts empty.

- No post was sent to a real social account. No platform credentials were supplied.
- Reddit returned HTTP 403 from this test machine. The app shows that source as unavailable and
  still returns curated ideas.
- Without `YOUTUBE_API_KEY`, the YouTube trending source is skipped.
- The free sample clip is generated locally (gradient + sine tone). Upload your own clip or connect an account for real content.
- Pexels stock footage is used only when PEXELS_API_KEY is set, with a visible "Footage from Pexels" credit.
- The scheduler marks due posts every 20 seconds but does not publish by itself. Press
  **Publish now** on a due post.
