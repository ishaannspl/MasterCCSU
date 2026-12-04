# Option 2 Guide: 100% Antigravity CLI (`agy`) on Ubuntu VPS (Zero Laptop Work)

Is setup ke baad **main khud (`agy` headless agent)** roz subah **`06:45 AM IST`** par cloud VPS par:
- `ccsuautomation.beforelive.in` se aaj ke PDFs download karunga
- Khud visually har page padh kar exact cutouts + straight headlines + **`3332×3744`** photo-first layout banaunga
- Aapke Telegram par bhej dunga, aur Telegram par aapke kisi bhi Hinglish message ya screenshot par **usi quality se khud edit karke wapas bhejunga** — chahe aapka laptop hamesha band rahe!

---

## Step 1: Ubuntu Cloud VPS Lo (2 min)
Koi bhi **Ubuntu 22.04 / 24.04** VPS le sakte ho (`2 GB+ RAM` recommended):
- **Free:** Oracle Cloud Always Free VM (Ubuntu x64 ya ARM64)
- **Paid (₹300–450/mo):** Hetzner CX22 / DigitalOcean / Hostinger KVM1 / Contabo

---

## Step 2: Repo Clone & 1-Command Install
VPS par SSH se login karke ye run karo:

```bash
sudo git clone https://github.com/ishaannspl/MasterCCSU.git /opt/MasterCCSU
sudo chown -R $USER:$USER /opt/MasterCCSU
bash /opt/MasterCCSU/vps_agent/setup_vps.sh /opt/MasterCCSU
```

Ye script Python `.venv`, Tesseract, Poppler, `agy` CLI (`~/.local/bin/agy`), `systemd` Telegram bot service, aur subah `06:45 AM IST` cron sab khud install kar degi.

---

## Step 3: Apne Details `.env` Mein Daalo
```bash
nano /opt/MasterCCSU/vps_agent/.env
```
Ye 5 values bhar ke save karo (`Ctrl+O`, `Enter`, `Ctrl+X`):
```env
CCSU_SITE_URL=https://ccsuautomation.beforelive.in
CCSU_SITE_USER=<aapka_username>
CCSU_SITE_PASS=<aapka_password>
TELEGRAM_BOT_TOKEN=<BotFather_token>
TELEGRAM_CHAT_ID=<aapka_chat_id>
```

---

## Step 4: Ek Baar Antigravity CLI (`agy`) Sign-In Karo
VPS terminal mein run karo:
```bash
~/.local/bin/agy
```
1. SSH environment detect karke `agy` ek **Google Sign-in URL** print karega.
2. Us URL ko laptop/phone browser mein khol kar apne Google/Antigravity account se login karo.
3. Browser par mila **authorization code** wapas VPS terminal me paste karke Enter dabao.
4. Login hone par `/exit` likh kar bahar aa jao *(credentials save ho gaye — dubara login nahi maangega)*.

---

## Step 5: 24/7 Telegram Bot Start & Test Karo
```bash
sudo systemctl enable --now ccsu-agy-bot
sudo systemctl status ccsu-agy-bot
```
Ab Telegram par apne bot ko **`/run`** bhejo (bot apne aap old Cloudflare webhook clear karke VPS polling shuru kar dega) — aur dekho **Antigravity agent khud cloud se aaj ka collage banakar bhejega!**

Test ke liye direct terminal se bhi chala sakte ho:
```bash
/opt/MasterCCSU/ccsu-pipeline/.venv/bin/python /opt/MasterCCSU/vps_agent/run_daily_agy.py
```
Logs dekhne ke liye:
```bash
tail -f /opt/MasterCCSU/vps_agent/daily.log
journalctl -u ccsu-agy-bot -f
```
