# Daily Job Digest: Setup Guide

Total time: about 15 minutes. Nothing here costs money.

You'll have 5 files:

| File | What it is |
|---|---|
| `config.yaml` | **The only file you edit**: titles, salary minimum, companies, sources |
| `job_digest.py` | The script (no need to touch) |
| `requirements.txt` | Tells GitHub which Python packages to install |
| `daily-jobs.yml` | The 8:00 AM schedule |
| `SETUP.md` | This guide |

---

## Step 1: Get your Gmail "App Password"

Your normal Gmail password won't work for scripts. Google gives you a separate 16-character password for this.

1. Go to <https://myaccount.google.com/security> and make sure **2-Step Verification** is turned on (required).
2. Go to <https://myaccount.google.com/apppasswords>.
3. Name it `Job Digest` and click **Create**.
4. Copy the 16-character password and keep the tab open until Step 4. (Spaces don't matter.)

## Step 2: Get your free JSearch API key

JSearch is the source that covers LinkedIn, Indeed, Glassdoor and others.

1. Go to <https://rapidapi.com> and create a free account.
2. Search for **JSearch** (by OpenWeb Ninja) and open it.
3. Open the **Pricing** tab and subscribe to the free **Basic** plan (200 requests/month, no credit card).
4. Go back to the **Playground** tab. Your key is the value next to **X-RapidAPI-Key** in the code snippet. Copy it.

## Step 3: Create the GitHub repository

1. On GitHub, click **+ → New repository**. Name it `job-digest`, choose **Private**, and click **Create repository**.
2. Click **uploading an existing file** (or **Add file → Upload files**). Drag in `job_digest.py`, `config.yaml` and `requirements.txt`. Click **Commit changes**.
3. Click **Add file → Create new file**. In the filename box, type exactly:
   `.github/workflows/daily-jobs.yml`
   (When you type each `/`, GitHub turns it into a folder.)
4. Open `daily-jobs.yml` on your computer, copy everything, and paste it into the big editor box. Click **Commit changes**.

## Step 4: Paste your keys into GitHub as Secrets

Secrets are encrypted. They never appear in your code or logs.

1. In your repo, click **Settings** (top tab bar).
2. In the left sidebar, click **Secrets and variables → Actions**.
3. Click **New repository secret** and add these three, one at a time. The names must match exactly:

| Name | Value |
|---|---|
| `GMAIL_ADDRESS` | your full Gmail address |
| `GMAIL_APP_PASSWORD` | the 16-character password from Step 1 |
| `JSEARCH_API_KEY` | the key from Step 2 |

Click **Add secret** after each.

## Step 5: Test it now

1. Click the **Actions** tab. If GitHub asks, click **I understand my workflows, go ahead and enable them**.
2. In the left list, click **Daily job digest**, then **Run workflow → Run workflow**.
3. Wait about a minute. A green checkmark means success, and the email should be in your inbox (check Spam the first time and mark it "Not spam").
4. If it shows a red X, click the run, then the **digest** step. The error is at the bottom. Paste it to me and I'll fix it.

After this, it runs by itself every day at about 8:05 AM Central, including across daylight saving changes.

---

## Editing it later

1. In your repo, click `config.yaml`, then the **pencil icon** (top right of the file).
2. Make your change and click **Commit changes**. It takes effect on the next run.

Common edits:

- **Add a job title:** add a line like `  - Technical Product Manager` under `job_titles:`
- **Change the salary minimum:** change `min_salary: 130000`
- **Add a company:** add a line under `companies:` (see the comments in the file for how to find the `id`)
- **Turn a source off:** change `true` to `false` under `sources:`
- **Change the time:** it's set to 8 AM Central by `timezone` in `config.yaml`. To change the hour, edit both the `cron:` line in `.github/workflows/daily-jobs.yml` and the `'8'` near the bottom of that file.

---

## Good to know

- **"Salary not listed" section:** many remote jobs don't post pay, so those are in a second section instead of being dropped. Set `include_unlisted_salary: false` to hide them.
- **Salary ranges:** by default a job qualifies if the *top* of its range is $130k or more. Set `salary_match: min` to require the bottom of the range to qualify.
- **Not literally "all sites":** the script combines JSearch, Remotive, RemoteOK, We Work Remotely, and the career pages of the companies you list (Greenhouse, Lever, Ashby). LinkedIn, Indeed and Glassdoor are covered through JSearch only, so a few postings may be missed.
- **JSearch limit:** the free plan allows 200 requests a month. The default 4 searches a day uses about 120. If you add more `search_queries`, you could hit the cap.
- **Timing:** GitHub sometimes starts scheduled runs a few minutes late, and rarely much later.
- **Inactivity:** if you make the repo public, GitHub pauses scheduled runs after 60 days without activity. Keeping it Private avoids this.
- **If a source breaks**, the digest still sends and adds a "Heads up" note at the bottom naming the source that failed.
