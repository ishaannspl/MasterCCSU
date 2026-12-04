# Option 1 Setup Guide: 100% Cloud + Telegram Control (₹0 Extra Server)

Is setup ke baad aapka **laptop band rahe tab bhi** roz subah `07:15 AM IST` par collage banega aur **phone ke Telegram** par aa jayega. Aur phone se hi `/drop 5 8` bhej kar 20 second mein collage update ho jayega.

---

## Step 1: Private GitHub Repo banao (2 min)
1. GitHub par ek **Private** repository banao (e.g. `ccsu-collage-cloud`).
2. `D:\MASTER-CCSU` mein sirf zaroori code push karo (`.gitignore` already saare secrets `.auth/`, `.env`, `site-sync.local.json`, aur purane `collage-*` folders ko exclude kar chuka hai):
   ```powershell
   cd D:\MASTER-CCSU
   git init -b main
   git add .gitignore fetch_and_prepare.py edit_collage.py cloud_collage_runner.py smart_edit_from_telegram.py telegram_notify.py ocr-models .github cloudflare-worker ccsu-pipeline
   git status   # verify koi .env, .auth, ya bot-config.json list mein NA ho!
   git commit -m "Initial cloud collage automation"
   git remote add origin https://github.com/<YOUR_USER>/ccsu-collage-cloud.git
   git push -u origin main
   ```

---

## Step 2: Telegram Bot banao (1 min)
1. Telegram par `@BotFather` open karo -> `/newbot` -> naam aur username do -> **Bot Token** copy karo (`TELEGRAM_BOT_TOKEN`).
2. `@userinfobot` par `/start` bhejo -> apna numeric **Chat ID** copy karo (`TELEGRAM_CHAT_ID`).
3. Apne naye bot ko Telegram par ek baar `/start` bhej do (taaki bot aapko message bhej sake).

---

## Step 3: GitHub Secrets daalo (2 min)
GitHub Repo -> **Settings -> Secrets and variables -> Actions -> New repository secret**:
- `CCSU_SITE_URL` = `https://ccsuautomation.beforelive.in`
- `CCSU_SITE_USER` = live dashboard ka username
- `CCSU_SITE_PASS` = live dashboard ka password
- `GEMINI_API_KEY` = aapki Gemini API key
- `TELEGRAM_BOT_TOKEN` = BotFather se mila token
- `TELEGRAM_CHAT_ID` = aapka numeric chat ID

*(Test karne ke liye GitHub -> **Actions -> Daily CCSU Collage -> Run workflow** click karo — 2–3 min mein Telegram par aaj ka collage aa jayega!)*

---

## Step 4: Phone se `/drop 5 8` + Exact `06:45 AM IST` Cron ke liye Free Cloudflare Worker (3 min)
1. [dash.cloudflare.com](https://dash.cloudflare.com) par free account banao -> **Workers & Pages -> Create -> Hello World Worker** -> `worker.js` ([cloudflare-worker/worker.js](cloudflare-worker/worker.js)) ka code paste karke **Deploy** karo.
2. Worker **Settings -> Variables and Secrets** mein ye 4 secrets add karo:
   - `TELEGRAM_BOT_TOKEN`
   - `ALLOWED_CHAT_ID` (aapka Telegram chat ID)
   - `GH_REPO` (`ishaannspl/MasterCCSU`)
   - `GH_TOKEN` (GitHub Fine-grained PAT: sirf is repo par `Actions: Read and write` permission)
3. Worker **Settings -> Trigger Events -> Cron Triggers** mein `15 1 * * *` add karo (`06:45 AM IST` = `01:15 UTC` — `wrangler.toml` mein bhi configured hai; GitHub Actions cron skip hone par bhi ye exact time par trigger bhejega).
4. Browser mein ek baar ye URL open karke Telegram webhook set karo:
   ```text
   https://api.telegram.org/bot<TELEGRAM_BOT_TOKEN>/setWebhook?url=https://<YOUR_WORKER>.workers.dev
   ```

---

## Roz Kaise Use Hoga?
- **Subah 07:15 AM IST:** GitHub Actions automatically `pages.zip` fetch karke, Gemini Vision + ruler check + `reading_order` + `simplepack` chala kar Telegram par collage + `#1..#N` list bhej dega.
- **Phone se change (3 tareeke):** Telegram mein koi bhi bhejo:
  1. **Number se:** `/drop 5 8` (collage ke saath aane wali visual-order list ke numbers se)
  2. **Seedha Hinglish mein:** `"amar ujala ki 10 december wali hata do"` ya `"jagran rally ko upar photo row mein daalo"`
  3. **Photo / Screenshot bhej kar:** collage par news ko circle karke ya cropped screenshot bhejo + caption mein likho `"ye hata do"` — AI screenshot dekh kar khud us news ko pehchan lega aur naya collage bhej dega!
  - `/restore 5` -> wapas laane ke liye
  - `/photo 4` / `/text 4` -> kisi story ko top photo row mein lane/hatane ke liye
  - `/run` -> manually dubara run karne ke liye
