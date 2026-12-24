# PostPilot

PostPilot is a multi-client social media manager for short vertical videos. It works for **any** niche or topic.

For each client, PostPilot can:

- Find trends for the client's niche (Google Trends, Reddit, YouTube, plus evergreen ideas).
- Pick free music (a built-in local beat, the clip's own audio, or a music URL).
- Make a real vertical video (1080x1920, 15-30 seconds, MP4 with H.264 video and AAC audio) with
  beat-matched cuts, a title card, captions, and a free sample clip or an uploaded clip.
- Write per-platform copy and hashtags for TikTok, Instagram and YouTube.
- Schedule posts. A background loop marks a scheduled post as **due** when its time comes.
- Sign in to YouTube from a client (**Connect YouTube** / **Disconnect**). The refresh token is
  stored encrypted, and the access token is refreshed before each upload. Hidden when Google keys are missing.
- Auto publish due posts with retries and backoff from a protected cron endpoint (safe to call every minute).
- Publish to TikTok, Instagram or YouTube when an account is connected. If no account is connected,
  the post goes to the **Ready to post** tray instead, where you can download the video.
- Save finished videos to optional S3-compatible storage (Backblaze B2), and optional external
  browser rendering behind `BROWSER_RENDER_URL`. Both fall back to the current local behaviour when unset.
- Show a results page per client (counts by status, views/likes/comments when stats are connected).
- Sell three plans with server-side limits (Free, Creator NGN 3,000 a month, Business NGN 10,000 a month) with Paystack. Without keys it runs in test mode.
- Send read-only client approval links (Approve / Request changes, no login), show a month calendar per client and make a light weekly report per client.
- Keep Terms, Privacy and a data deletion page. Confirmed deletion really removes the account data; billing records stay.

All plan limits and paid checks are on the server. A blocked request gets HTTP 402 with a plain message that names the limit and how to upgrade. A plan that drops or expires never deletes data.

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

- New accounts always start on the Free plan (1 client, 3 videos a month, 10 AI scripts a month). Signing up does not make an account owner.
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

### Plans and limits (Phase 4)

| Plan | Price | Clients | Videos a month | AI scripts a month |
| --- | --- | --- | --- | --- |
| Free | NGN 0 | 1 | 3 | 10 |
| Creator | NGN 3,000 a month | 5 | 30 | 100 |
| Business | NGN 10,000 a month | 25 | 150 | 500 |
| Owner (master code) | Free | unlimited | unlimited | unlimited |

- Every check is on the server: adding a client, making a video (Maker) and AI copy (`/api/copy`
  when an AI key is set). A blocked request gets HTTP 402 and the app shows a plain message that
  names the limit and the upgrade, for example: "Free plan allows 1 client. Upgrade to Creator
  for 5 clients."
- Video usage is counted per calendar month (UTC) in `video_usage`; AI scripts use `ai_usage`.
- When a plan expires or is cancelled, the account drops to Free limits. Saved clients, posts,
  videos and captions are **never deleted**; only new work over the limit is blocked.
- Paid accounts from before the three plans (raw `plan='active'` with no paid tier) keep
  Business limits.
- Paystack checkout takes a plan slug (`creator` or `business`), amount 3,000 or 10,000 NGN, and
  uses the plan code from `PAYSTACK_PLAN_CREATOR` / `PAYSTACK_PLAN_BUSINESS` (or the owner
  Settings page). If a code is missing, checkout says which env var to set and does not charge.

**Approval links.** On any post in Posts & results, press **Approval link**. The app shows the
full link (`/approve/<token>`). The client opens it with no login and sees a read-only preview
(video or thumbnail, caption, hashtags, description) with **Approve** and **Request changes**.
The answer and note show in the owner app and on the approval page. **New link** replaces the
token (old link stops working) and **Revoke** kills it. Tokens are 32 random bytes from
`secrets.token_urlsafe` (about 43 characters) and the public API returns only the post preview.

**Calendar.** Each client has a **Calendar** tab: a phone-friendly month grid with scheduled,
posted and failed posts. Tap a day to list that day's posts.

**Weekly report.** Each client has a **Report** tab: posts made, videos made, posts failed, the
top post by views (when stats exist), and a plain summary. It is a light database read (no AI,
no external calls).

**Legal and data.** Pages at `/terms`, `/privacy` and `/data-deletion`. In the app, **Settings →
Delete my account and data** needs your password and the typed word `DELETE`. It deletes the
account, sessions, clients, posts, media files, connected tokens, usage counts and pending
sign-in states. Billing and payment rows stay for accounting and tax. Normal users never see
API keys or the master code area; once an owner exists, the master code box is hidden from
everyone else.

### Cancelled subscriptions

When Paystack sends `subscription.disable` or `subscription.notcreate`, the account keeps access
until `plan_expires_at`. After that date the account drops to Free limits (raw plan set to
`locked`) and its data is kept.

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
3. Subscriptions → Plans: create two monthly plans in **NGN**: **Creator** at **3,000** and
   **Business** at **10,000**. Copy each plan code (`PLN_…`).
4. Settings → API Keys & Webhooks: set the webhook URL to `https://YOUR-DOMAIN/api/billing/webhook`.
5. Keys to supply: `PAYSTACK_SECRET_KEY`, `PAYSTACK_PUBLIC_KEY`, `PAYSTACK_PLAN_CREATOR`,
   `PAYSTACK_PLAN_BUSINESS`. Legacy `PAYSTACK_PLAN_NGN` / `PAYSTACK_PLAN_USD` still work for old
   single-plan checkouts.
6. Set `POSTPILOT_PUBLIC_URL` to your HTTPS URL and `POSTPILOT_SECURE_COOKIES=1` on HTTPS.

Paystack verifies payments in two ways: the return page calls `/api/billing/verify`, and the
webhook (`x-paystack-signature`, HMAC-SHA512) activates the plan. Activation is safe to repeat.

### 2. Google / YouTube (sign-in, uploads and optional trends)

1. Go to Google Cloud Console, create a project, and enable **YouTube Data API v3**.
2. Create an **API key** for trending videos and stats (optional): `YOUTUBE_API_KEY`.
3. Create an **OAuth client** (type: **Web application**). Under **Authorized redirect URIs**,
   add `https://YOUR-DOMAIN/api/oauth/youtube/callback` (exact match, for example
   `https://postpilot.onrender.com/api/oauth/youtube/callback`). Copy the client ID and secret.
   Set them in the server environment as `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`.
   `TOKEN_ENCRYPTION_KEY` must also be set (the refresh token is encrypted with it).
4. When all three are set, each client page shows **Connect YouTube**. Press it, sign in with
   Google, and allow the `youtube.upload` scope. The app stores the refresh token and access
   token encrypted and redirects back to the client page. **Disconnect YouTube** removes them.
   If the keys are missing, the button and routes stay hidden/off (start/callback return 404).
5. Before each upload, PostPilot uses the stored refresh token to get a fresh access token.
   If Google refuses the refresh, the post fails with a clear message to connect again.
6. The owner-only server access token (`YOUTUBE_ACCESS_TOKEN`, Settings page) still works as
   before for the owner account. Normal users only use their own per-client tokens or sign-in.
7. Google may ask for an audit before uploads from unverified apps are public. Until then,
   uploads can be limited to private.

**Google limits (checked Dec 2026):** default quota is 100 `videos.insert` uploads per day per
project (1 unit each) plus 100 `search.list` calls and 10,000 units per day for other methods
(stats, etc.). Quotas reset at midnight Pacific Time. OAuth consent screens in **Testing** status
with an External user type issue refresh tokens that expire after **7 days** (up to 100 test users).
Move the app to **In production** to stop the weekly reconnect. Unverified projects that request
sensitive scopes have a 100-user cap until Google verifies the app.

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

### 5. Auto publish with retries and Upstash QStash (free)

The endpoint `POST /api/cron/publish` publishes every due post. It needs `CRON_SECRET` in the
server environment. Send the secret in either header:

- `Authorization: Bearer <CRON_SECRET>` (preferred)
- `X-Cron-Secret: <CRON_SECRET>`

When `CRON_SECRET` is empty the endpoint is off (HTTP 503). A wrong or missing header gets HTTP
401. The secret is never logged or returned in a response.

**Exact Upstash QStash setup (free tier, no credit card):**

1. Go to <https://console.upstash.com/qstash> and sign in or sign up. Do **not** add a payment
   method: adding one moves all resources to paid plans. The free plan allows **1,000 messages a day**
   and 10 active schedules. Each delivery attempt counts as one message.
2. Set `CRON_SECRET` on Render (or your server) to a random long value. Example generator:
   `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
3. In the QStash console open **Schedules** → **Create Schedule** (or use the API call below).
   - **Destination URL:** `https://YOUR-DOMAIN/api/cron/publish`
   - **Method:** `POST`
   - **Cron expression:** `*/2 * * * *` (**every 2 minutes**) or `*/5 * * * *` (every 5 minutes).
     The endpoint itself is safe to call every minute, but **every minute = 1,440 messages a day,
     which is more than the free 1,000**. Every 2 minutes = 720/day; every 5 minutes = 288/day.
   - **Header:** `Upstash-Forward-Authorization` with value `Bearer YOUR_CRON_SECRET`.
     QStash strips the `Upstash-Forward-` prefix and sends it as `Authorization: Bearer …`.
     You can use `Upstash-Forward-X-Cron-Secret: YOUR_CRON_SECRET` instead.
   - **Body:** `{}` (JSON) or empty.
4. Or create the schedule with one curl call (replace the token, domain and secret):

```sh
curl -X POST "https://qstash.upstash.io/v2/schedules/https://YOUR-DOMAIN/api/cron/publish" \
  -H "Authorization: Bearer $QSTASH_TOKEN" \
  -H "Upstash-Cron: */2 * * * *" \
  -H "Upstash-Forward-Authorization: Bearer YOUR_CRON_SECRET" \
  -H "Content-Type: application/json" -d '{}'
```

How retries work on the PostPilot side:

- Each due post is claimed with one atomic database update, so two calls cannot publish the same
  post twice. Calling again after a successful call publishes nothing.
- A failed publish keeps the error on the post and retries up to 3 times (4 attempts in total)
  with waits of 60 seconds, 5 minutes and 15 minutes. After the last attempt the post is marked
  **failed** and the error stays visible.
- A post that needs a manual tray (account not connected) goes to **Ready to post** and is not retried.
- The endpoint returns HTTP 200 with a small summary (`processed`, `published`, `retrying`,
  `failed`, `tray`), so QStash does not retry a completed batch.

### 6. Object storage: Backblaze B2 (free 10 GB, no card for private buckets)

Finished videos and thumbnails are saved to S3-compatible storage when these env vars are set:
`B2_KEY_ID`, `B2_APP_KEY`, `B2_BUCKET`, `B2_ENDPOINT`, `B2_REGION`. When any is missing,
videos stay on the local disk as before (`DATA_DIR/media`) and nothing breaks.

1. Sign up at <https://www.backblaze.com/cloud-storage> (free, no card needed for private buckets;
   public buckets ask for email/card verification).
2. Create a **private** bucket (for example `postpilot-videos`). Note its **Endpoint**, for
   example `https://s3.us-west-004.backblazeb2.com`; the region is `us-west-004`.
3. Open **Application Keys** → **Add a New Application Key**. Allow access to that bucket only,
   with **Read and Write** capability. Copy the **keyID** and **applicationKey** (shown once):
   these are `B2_KEY_ID` and `B2_APP_KEY`. Do not use the master key.
4. Set `B2_BUCKET`, `B2_ENDPOINT`, `B2_REGION` as well, then redeploy.
5. The app uploads each finished video/thumbnail with an AWS Signature V4 PUT. Because the bucket
   stays private, the API returns short-lived signed GET links (valid 7 days) for the player,
   preview and download. The app key is never sent to the browser or logged.
6. If an upload fails, the post still works from the local file; the storage field shows `local`.

**Backblaze B2 free limits (checked Dec 2026):** first **10 GB storage free** (no time limit), free
egress up to **3× your monthly average storage**, and Class A/B/C API calls (PUT, GET, list) are
free. Above 10 GB storage is $6.95/TB per month; extra egress is $0.01/GB. No AWS SDK is installed;
signing uses a small stdlib helper.

### 7. Optional browser render worker (`BROWSER_RENDER_URL`)

Free Render web services have **512 MB RAM and 0.1 CPU**, so a headless browser will not run there.
PostPilot does **not** install a browser on the main server.

- **When `BROWSER_RENDER_URL` is empty (default):** the Maker uses the current ffmpeg route. The
  Maker page and Settings page say **server ffmpeg (BROWSER_RENDER_URL is not set)**.
- **When `BROWSER_RENDER_URL` is set:** the Maker sends the render job to that URL and waits for
  the MP4. The job is `POST` multipart/form-data with fields `file` (input clip), `title`,
  `caption`, `duration`, `bpm`, `beat_cuts`, `template`, `voiceover_text`, `voice`. The worker
  must reply HTTP 200 with the finished `video/mp4` bytes in the body (within 240 seconds).
  The UI shows **browser render worker**. If the worker fails or returns no video, the app falls
  back to local ffmpeg and the UI says so.
- Run the worker on your own computer or any separate service. This repo ships no worker and no
  paid service is required. No extra Python package is needed on the main server.

### Optional keys

- `AI_API_KEY` (+ `AI_BASE_URL`, `AI_MODEL`): use an OpenAI-compatible model for the copywriter.
  Without it, a plain template copywriter writes the captions.
- `GROQ_API_KEY`: optional Groq fallback for the AI script writer (free tier).
- `PEXELS_API_KEY`: optional Pexels stock footage (feature stays off without a key; Pexels paused new keys).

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
| `PAYSTACK_PLAN_CREATOR`, `PAYSTACK_PLAN_BUSINESS` | Recurring monthly Paystack plan codes for Creator (NGN 3,000) and Business (NGN 10,000). From Paystack Dashboard → Subscriptions → Plans. |
| `PAYSTACK_PLAN_NGN`, `PAYSTACK_PLAN_USD` | Legacy single-plan codes, kept for old checkouts (optional). |
| `PRICE_NGN`, `PRICE_USD` | Legacy price overrides for the old single-plan path. Plan prices live in `plans.py`: Free 0, Creator 3,000, Business 10,000. |
| `AI_API_KEY`, `AI_BASE_URL`, `AI_MODEL` | Optional AI script writer (Gemini OpenAI-compatible endpoint). |
| `GROQ_API_KEY`, `PEXELS_API_KEY` | Optional Groq fallback and Pexels footage (off without keys). |
| `YOUTUBE_API_KEY`, `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_ACCESS_TOKEN` | YouTube trends, stats and owner-only manual token. |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Google OAuth client for the **Connect YouTube** sign-in. Feature stays hidden/off when missing. Redirect URI: `https://YOUR-DOMAIN/api/oauth/youtube/callback`. |
| `CRON_SECRET` | Secret for `POST /api/cron/publish`, sent as `Authorization: Bearer <secret>` or `X-Cron-Secret`. Empty = cron off. |
| `B2_KEY_ID`, `B2_APP_KEY`, `B2_BUCKET`, `B2_ENDPOINT`, `B2_REGION` | Optional Backblaze B2 storage for finished videos. Empty = local disk in `DATA_DIR/media`. |
| `BROWSER_RENDER_URL` | Optional external browser render worker. Empty = local ffmpeg route (shown in the UI). |
| `META_APP_ID`, `META_APP_SECRET`, `INSTAGRAM_USER_ID`, `INSTAGRAM_ACCESS_TOKEN` | Instagram Reels. |
| `TIKTOK_CLIENT_KEY`, `TIKTOK_CLIENT_SECRET`, `TIKTOK_ACCESS_TOKEN`, `TIKTOK_OPEN_ID` | TikTok posts. |
| `PADDLE_API_KEY`, `PADDLE_WEBHOOK_SECRET` | Reserved for Paddle (not active yet). |
| `FFMPEG_BIN` | Path to ffmpeg if you want to choose it yourself. |

## Using the app

1. **Landing page** (`/`): features, three plans (Free, Creator, Business), test-mode note,
   sign-up link and links to Terms, Privacy and Data deletion.
2. **Sign up / log in** (`/app`). New accounts start on the Free plan (1 client, 3 videos a
   month, 10 AI scripts a month). The first account can enter the master code under **Settings
   → First-time owner setup**; after an owner exists, normal users do not see that area.
3. **Clients**: add a client with name, description, niche, brand voice, posting times, timezone,
   country and platforms. The plan banner shows clients, videos and AI scripts used this month.
4. **Trends**: open a client and press **Find trends**. You get sources, why each trend is
   rising, a video idea and a music pick.
5. **Maker**: choose a trend, edit the title and caption, pick a source (free sample clip or your
   own upload), length (15-30s), music (auto, generated beat, or a music URL) and beat cuts.
   PostPilot writes copy for all three platforms if you did not already write it.
6. **Posts**: view the video, copy, schedule a time, **Publish now**, **Mark as posted**, or
   download the MP4. Create or revoke a client **approval link** here.
7. **Calendar / Report** (inside a client): a month view per client (tap a day for its posts)
   and a simple weekly report (posts made, videos made, failed, top post, plain summary).
8. **Ready to post tray**: posts that could not be published automatically (no connected account,
   or the platform refused) wait here with the video and copy for manual posting.
9. **Results** (inside a client): status counts and stats. **Refresh stats** pulls views, likes
   and comments for published posts when the platform token allows it.
10. **Plans** (`#/pricing`): the three plans, this month's usage, test mode, **Simulate payment**
    (local dev mode only), and Paystack checkout when keys are set.
11. **Settings**: your account and plan link, legal pages, **Delete my account and data**, and
    (owner only) server credentials with masked secrets. Enter `-` to clear a saved value.

## Files

```
main.py            FastAPI app: pages, all /api routes, paywall checks, scheduler
db.py              SQLite/Postgres adapter, schema, data folders, server-side settings, master code, rate limits
crypto.py          Fernet encryption for stored social tokens + one-time plaintext migration
net.py             URL safety check that blocks internal/private addresses
auth.py            Password hashing, sessions, plan labels
billing.py         Paystack provider (Creator/Business plan codes), Paddle placeholder, verify and webhook handling
plans.py           Three plans, prices and limits, effective plan resolution (owner, paid, free)
limits.py          Server-side client, video and AI script limit checks, usage counts, public plan state
approvals.py       Approval link tokens, public preview, Approve / Request changes decisions
insights.py        Month calendar grouping and light weekly report per client
trends.py          Trends from Google/Reddit/YouTube + curated ideas + music picks
copywriter.py      Per-platform copy: template, or AI when a key is set
maker.py           ffmpeg video maker, title/caption overlays, beat generator, optional worker route
social.py          YouTube, Instagram and TikTok adapters, publish, stats
youtube_oauth.py   YouTube sign-in: OAuth state, token exchange, encrypted refresh token, refresh before upload
publish_jobs.py    Cron auto publish, atomic claim, retries with backoff, error recording
storage.py         Optional Backblaze B2 S3 storage: SigV4 upload, signed GET links, local fallback
browser_render.py  Optional browser render worker client behind BROWSER_RENDER_URL
static/landing.html  Landing page (Jinja2)
static/app.html      App shell
static/app.js        App logic (hash router, no build step)
static/approve.html  Read-only client approval page (no login)
static/terms.html    Terms of service page
static/privacy.html  Privacy policy page
static/data-deletion.html  Data deletion steps page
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
missing-key refusal, and music URL blocking for internal addresses.

Phase 3 automation tests are in `tests/test_automation.py` and cover: YouTube sign-in hidden
without Google keys or encryption key, the OAuth start redirect and params, one-time state,
token exchange (mocked), encrypted refresh/access tokens at rest, refresh token hidden from the
API, access-token refresh before upload (mocked adapter upload), disconnect, and cross-account
isolation; cron auth (off without `CRON_SECRET`, 401 on wrong secret, no secret in responses),
publishing due posts once, skipping future and already-published posts, retry backoff and final
failure with error recorded, success after retry, and tray posts not retried; storage off keeping
local disk, B2 SigV4 PUT headers (mocked HTTP), signed GET links, upload keys and failure
fallback, serialized links and download redirect; browser worker off/on mode in `/api/meta`,
mocked worker request, worker error, Maker choosing the worker, and fallback to ffmpeg.
All tests passed on SQLite and on a local Postgres 16 server (**23 passed each**).

Phase 4 tests are in `tests/test_phase4.py` and cover: the three plans and prices, Free client
limit blocked on the server (402 with a plain message), upgrade to Creator/Business limits and a
plan drop that keeps all data while blocking new work over the limit, legacy paid accounts
keeping Business limits, owner free/unlimited access, video and AI script limits (AI blocked
only when an AI key is configured), Paystack checkout using `PAYSTACK_PLAN_CREATOR` /
`PAYSTACK_PLAN_BUSINESS` (mock HTTP, amounts 3000/10000 NGN, missing-code message), verify and
webhook activation by plan with underpayment and repeat-verify guards, cancellation dropping to
Free after expiry, approval links (random token, read-only public preview with no secrets,
Approve, Request changes with note, shown in the owner app, new link invalidates the old one,
revoke, cross-account refusal), calendar grouping and client filter, weekly report counts, top
post and summary with and without views data, legal pages, settings/master-code privacy for
normal users, and real confirmed account deletion (account, clients, posts, media files, usage
and sessions removed; billing records and server settings kept; other accounts untouched).
All tests (Phases 1 to 4) passed on SQLite and on a local Postgres 16 server (**34 passed each**).

Known limits in this build:

- Not tested against a real Neon database: Neon requires TLS and uses a pooled host. The local
  Postgres test used a Unix socket without TLS. The same `psycopg` driver and URL format are used.
- No migration of old SQLite rows into Postgres. A Neon database starts empty.

- Phase 4 limits, approvals, calendar, reports, legal pages and account deletion were tested by
  HTTP API tests. A browser preview check opened the landing page, signed up on Free, saw the
  plan usage banner, calendar (31 days, tap a day), weekly report (counts, top post, summary),
  pricing (three plans, Simulate Creator payment -> Creator active), created an approval link,
  answered Request changes then Approve on the no-login approval page, and saw "Client approved"
  in the owner app. No real phone screen was checked in this phase. No real Paystack plan codes
  or live card payment were tested; checkout and verify used a mocked Paystack response, and the
  webhook used a locally signed event.
- No real YouTube upload and no real Google sign-in were tested. The token exchange, refresh
  and upload adapter were mocked; no Google client ID or channel was supplied.
- No real Upstash QStash call was made. Cron calls were tested with local HTTP requests and a
  mocked publish function; the QStash schedule is documented above but not created.
- No real Backblaze B2 upload was tested. The HTTP PUT and signed URLs were checked against a
  mocked transport; no B2 bucket or key was supplied.
- No real browser render worker was tested. The worker request and fallback were tested with a
  mocked HTTP response and mocked Maker functions. The local ffmpeg route is unchanged and was
  tested in Phase 1/2.
- No post was sent to a real social account. No platform credentials were supplied.
- Reddit returned HTTP 403 from this test machine. The app shows that source as unavailable and
  still returns curated ideas.
- Without `YOUTUBE_API_KEY`, the YouTube trending source is skipped.
- The free sample clip is generated locally (gradient + sine tone). Upload your own clip or connect an account for real content.
- Pexels stock footage is used only when PEXELS_API_KEY is set, with a visible "Footage from Pexels" credit.
- The scheduler marks due posts every 20 seconds but does not publish by itself unless
  `POST /api/cron/publish` is called with `CRON_SECRET` (for example by QStash every 2 or 5
  minutes). You can always press **Publish now** on a due post.
