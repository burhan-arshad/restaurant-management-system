# StarOps ko live karna (50–60 restaurants)

## Server
Ek VPS (Ubuntu 24.04), kam az kam **2 CPU, 4 GB RAM, 80 GB SSD**, aur ek domain jiska DNS (A record) us server ke IP par ho.
Free hosting (Render free waghera) use na karein: so jati hai aur uploaded files mit sakti hain.

## Pehli dafa
```
curl -fsSL https://get.docker.com | sh
# project folder server par copy karein, phir:
cd project/deploy
cp .env.example .env
nano .env            # DOMAIN, DB_PASSWORD, SECRET_KEY bharein
docker compose up -d --build
docker compose logs -f app
```
Firewall me sirf 22, 80, 443 khuli rakhein. HTTPS khud lag jata hai.

Phir foran `https://aapka-domain` par apne admin email se login karein, password badlein, aur **My account → Two-step verification** on karein.

## Data kahan save hota hai
| Cheez | Jagah (server par) |
|---|---|
| Restaurants, users, menu, orders, invoices, payments | PostgreSQL, volume `starops_pgdata` |
| Owners ke 3D models aur payment receipts | volume `starops_appdata` → `/data/userdata/uploads/<restaurant>/` |
| Rozana backups (database + files) | volume `starops_appdata` → `/data/backups/` |

Apne laptop par `uvicorn` se chalayein to: database `data.db`, files `userdata/`, backups `backups/` (sab project folder me).

`docker compose down` data nahi mitata. **`docker compose down -v` sab mita deta hai, kabhi na chalayein.**

## Server se bahar backup (zaroori)
Server kharab ho jaye to usi par para backup bhi gaya. Har hafte admin panel se **Database & backups → Download everything** karein, ya cron se kisi doosri jagah copy karein:
```
cd project/deploy && docker compose cp app:/data/backups /root/offsite && rclone copy /root/offsite remote:starops
```

## Database restore
```
cd project/deploy
docker compose stop app
docker compose cp app:/data/backups/db-YYYYMMDD-HHMM.dump ./restore.dump
docker compose cp ./restore.dump db:/tmp/restore.dump
docker compose exec db pg_restore -U starops -d starops --clean --if-exists --no-owner /tmp/restore.dump
docker compose cp app:/data/backups/uploads ./uploads-restore      # agar files bhi gayab hon
docker compose start app
```

## Update
Nayi files copy karein, pehle backup lein, phir `docker compose up -d --build`.

## Admin password bhool jayein
```
docker compose exec app python -m app.admin_reset
```

## Hadein
- App **ek hi process** me chalti hai (live updates aur login limits memory me hain). `--workers` na barhayein. Is se bare scale par Redis lagana hoga.
- Ek server hai, to server band ho to app band. Uptime monitor (jaise UptimeRobot) `https://aapka-domain/healthz` par lagayein.
