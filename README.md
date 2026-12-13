# Daily Remote Job Digest

Every morning at about 8:00 AM Central, this project searches for jobs posted in the last 24 hours and emails you the ones that match your criteria:

- the job title matches (or closely resembles) one of your target titles
- the job is fully remote
- the salary is at least your minimum (jobs with no listed salary appear in a separate section)

It runs for free on GitHub Actions. No server or computer needs to be on.

## How it works

1. GitHub Actions starts the workflow on a schedule.
2. `job_digest.py` pulls listings from several sources.
3. It keeps only jobs posted in the lookback window (24 hours) whose title and location match.
4. It splits them into **salary at or above your minimum** and **salary not listed**, removes duplicates, and emails the digest to your Gmail.

**Sources**

| Source | What it covers | Needs a key? |
|---|---|---|
| JSearch (RapidAPI) | LinkedIn, Indeed, Glassdoor and others via Google for Jobs | Yes (free plan) |
| Company career pages | Companies you list that use Greenhouse, Lever or Ashby | No |
| Remotive, RemoteOK, We Work Remotely | Remote-only job boards | No |

LinkedIn, Indeed and Glassdoor are covered only through JSearch, which returns 10 results per search, so some postings will be missed.

## Files

| File | Purpose |
|---|---|
| `config.yaml` | **The only file you normally edit.** Titles, salary minimum, sources, companies. |
| `job_digest.py` | The script. |
| `requirements.txt` | Python packages the workflow installs. |
| `.github/workflows/daily-jobs.yml` | The schedule and the steps GitHub runs. |

## Setup

### 1. Gmail app password
Your normal Gmail password won't work for scripts.
1. Turn on 2-Step Verification at <https://myaccount.google.com/security>.
2. Create an app password at <https://myaccount.google.com/apppasswords>, named `Job Digest`.
3. Copy the 16-character password.

### 2. JSearch API key
1. Create a free account at <https://rapidapi.com>.
2. Open the **JSearch** API (by OpenWeb Ninja) and **subscribe to the free Basic plan** (200 requests/month, no credit card). Subscribing is required, and without it you will get a 403 error.
3. Copy the key shown next to `X-RapidAPI-Key`.

### 3. Add the secrets to GitHub
In this repo go to **Settings → Secrets and variables → Actions → New repository secret** and add:

| Name | Value |
|---|---|
| `GMAIL_ADDRESS` | your full Gmail address |
| `GMAIL_APP_PASSWORD` | the 16-character app password |
| `JSEARCH_API_KEY` | your RapidAPI key |

The names must match exactly. Paste only the value, with no quotes or spaces.

### 4. Test it
Open the **Actions** tab, choose **Daily job digest**, then **Run workflow**. A green check and an email in your inbox (check Spam the first time) means it works. Manual runs skip the 8 AM check, so you can run them any time.

## Editing the settings

Open `config.yaml` on GitHub, click the pencil icon, make the change, and commit. It takes effect on the next run.

| To do this | Change this in `config.yaml` |
|---|---|
| Add a job title | Add a line under `job_titles:` such as `  - Technical Product Manager` |
| Skip titles with a word in them | Add it under `exclude_title_keywords:` |
| Change the salary minimum | `min_salary: 130000` |
| Require the bottom of a salary range to qualify | `salary_match: min` (default `max` uses the top of the range) |
| Hide jobs with no listed salary | `include_unlisted_salary: false` |
| Turn a source on or off | `true` or `false` under `sources:` |
| Add a company | Add a line under `companies:` (see below) |
| Change the JSearch searches | Edit `search_queries:` (each one uses one request a day) |
| Change how far back JSearch looks | `jsearch_date_posted:` (`today`, `3days`, `week`, `month`; default `today`) |
| Skip the email on days with no matches | `email_if_empty: false` |

### Adding a company
Open the company's careers page, click any job, and look at the address:

- `boards.greenhouse.io/XXXX` or `job-boards.greenhouse.io/XXXX` → `ats: greenhouse, id: XXXX`
- `jobs.lever.co/XXXX` → `ats: lever, id: XXXX`
- `jobs.ashbyhq.com/XXXX` → `ats: ashby, id: XXXX`

```yaml
companies:
  - { name: Example Co, ats: greenhouse, id: exampleco }
```

Careers pages on other systems (Workday and similar) can't be read. A wrong ID doesn't break anything. It just adds a note to the email.

### Changing the schedule
The workflow has two cron lines (13:00 and 14:00 UTC) so it stays at 8 AM Central through daylight saving changes. The script only runs on the one that falls at 8 AM local time. To change the hour, edit the `cron:` line and the `'8'` near the bottom of `.github/workflows/daily-jobs.yml`. GitHub can start scheduled runs a few minutes late.

## Reading the email

Each digest has up to three parts:

- **Remote, salary $130,000+**: matching jobs with a listed salary at or above your minimum.
- **Remote, matching title, salary not listed**: matching jobs with no salary shown. Check the pay yourself.
- **Run summary** (bottom): for each source, how many listings were fetched, how many were posted in the last 24 hours, how many matched your titles, and how many were kept. Use this to see where jobs are being filtered out. It also shows sample JSearch results and the age of each source's newest listing.
- **Heads up** (red, only if something failed): which source or search had a problem.

## Troubleshooting

| Message | Meaning and fix |
|---|---|
| `JSearch ... 403 Forbidden` | Not subscribed to the JSearch plan, or the key is wrong. Subscribe to Basic on RapidAPI and re-enter `JSEARCH_API_KEY`. |
| `JSearch ... 429` | Monthly quota used up or rate limit hit. Check your usage on RapidAPI or cut `search_queries`. |
| `JSearch ... Read timed out` | JSearch was slow. The script waits 90 seconds and retries once, and each search fails on its own. Usually clears by the next day. |
| `JSearch skipped: JSEARCH_API_KEY secret is not set` | The secret is missing or misnamed. |
| Company shown as not found | The company's board ID is wrong or the company changed its careers system. Fix the ID or delete the line. |
| Workflow fails at the email step | Check `GMAIL_ADDRESS` and `GMAIL_APP_PASSWORD`. The app password must be the 16-character one, not your Gmail password. |
| Few or no results | Read the Run summary. Few jobs posted in the last 24 hours is normal for some sources. If many jobs are fetched but none match, review `job_titles` and `exclude_title_keywords`. |
| "Node.js 20 is deprecated" warning | Harmless notice. The workflow uses current action versions (`checkout@v5`, `setup-python@v6`). |

## Limits and notes

- **JSearch free plan:** 200 requests a month. Four searches a day uses about 120, and a retry after a timeout uses more. Adding searches or setting `jsearch_pages` above 1 can exceed it.
- **Remote detection:** JSearch's own "remote" flag is unreliable, so the script also treats a job as remote if its title, location or description says so, or its location is "Anywhere". Anything marked hybrid is excluded.
- **Location filter:** remote jobs limited to other countries are dropped using the keyword lists in `config.yaml`. Many "remote" US roles are limited to certain states, so check before applying.
- **Salary:** pulled from structured fields where available, otherwise parsed from the description text. Hourly and monthly pay is converted to a yearly figure.
- **Inactivity:** a public repo has its scheduled runs paused by GitHub after 60 days without activity. A private repo avoids this.
- **Not guaranteed to be complete:** job sites change their formats, and a source can break without warning. The digest helps you find jobs but isn't a complete record of every posting.

## Local testing (optional)

```bash
pip install -r requirements.txt
export JSEARCH_API_KEY=your-key
python job_digest.py --dry-run     # prints the digest instead of emailing it
```
