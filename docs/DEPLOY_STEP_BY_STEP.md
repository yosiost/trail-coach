# Deploy your own Trail Coach — step by step

No terminal, no code. You need about 15 minutes, a GitHub or Google account,
and a payment card for the AI provider.

What you end up with: your own private Trail Coach at a web address, that you
open on your phone like an app.

---

## Step 1 — Get an AI key (Anthropic)

Trail Coach uses an AI model to coach you. You bring your own key, so you pay
the AI provider directly for what you use, and nobody else sees your data.

1. Go to <https://console.anthropic.com> and sign up.
2. Open **Billing** and add a small amount of credit (e.g. $5–10).
3. **Set a monthly spend limit** in the billing / limits settings. This is
   your safety net: the key can never cost more than this.
4. Open **API Keys** → **Create Key**. Name it `trail-coach`.
5. Copy the key (it starts with `sk-ant-`) and keep it somewhere safe for
   Step 3. You will not be able to see it again.

> Prefer another provider (OpenAI, Gemini, Groq…)? That works too — see
> [Configuration](../README.md#configuration). If you're unsure, stay with
> Anthropic: the defaults are set up for it.

## Step 2 — Click "Deploy to Render"

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/yosiost/trail-coach)

1. Click the button above.
2. Sign up to Render — the quickest way is **Sign in with GitHub** or
   **Google**.
3. Render shows what it will create for you: a **web service** (the app) and a
   **database** (your training data). You don't need to change anything.

## Step 3 — Fill in two values

Render asks for two values:

| Field | What to put |
|-------|-------------|
| `APP_PASSWORD` | A password you choose. You'll use it to log in to your coach. |
| `LLM_API_KEY` | The key from Step 1 (`sk-ant-…`). |

Click **Apply** (or **Deploy**). Render builds the app — this takes about
3–5 minutes. Wait until it shows **Live**.

## Step 4 — Open it and set up

1. In Render, click your `trail-coach` service and open its address (it looks
   like `https://trail-coach-xxxx.onrender.com`).
2. Log in with your `APP_PASSWORD`.
3. The setup wizard walks you through your profile, goal race, plan and
   activity source.

## Step 5 — Put it on your phone

Open the same address on your phone and log in, then:

- **iPhone (Safari):** Share button → **Add to Home Screen**.
- **Android (Chrome):** ⋮ menu → **Add to Home screen** / **Install app**.

It now opens like a regular app.

---

## Good to know before you rely on it

- **The free database expires after 30 days.** Render's free Postgres becomes
  inaccessible 30 days after it's created, and Render deletes it (with your
  data) 14 days after that unless you upgrade it to a paid plan. If you plan to
  use Trail Coach for a whole training block, upgrade the database in Render
  before day 30, or move to a free database that doesn't expire (e.g.
  [Neon](https://neon.tech)) by setting `DATABASE_URL`. Check Render's current
  free-tier terms: <https://render.com/docs/free>.
- **The free web service sleeps.** After a while without use, the first open
  takes ~30 seconds to wake up. That's normal.
- **Costs.** Render's free tier costs nothing. The AI key is billed per use by
  your provider — your spend limit from Step 1 caps it.
- **Your key stays yours.** It is stored only in your own Render account.

## Something went wrong?

- **Build failed:** in Render, open the service → **Logs**, and check the last
  red lines. Most often a value from Step 3 is missing.
- **Can't log in:** the password is the `APP_PASSWORD` you typed in Step 3. You
  can change it in Render → service → **Environment**.
- **The coach doesn't answer:** the AI key is wrong or out of credit. Check it
  in Render → service → **Environment** → `LLM_API_KEY`, and your balance in the
  Anthropic console.
