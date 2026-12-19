# FairPrice AI — Production Deployment & O'zbekiston GTM Qo'llanmasi

## 1. Server va ma'lumotlar lokalligi (O'zbekiston)
* O'zbekiston Respublikasining «Shaxsga doir ma'lumotlar to'g'risida»gi qonuni talabiga muvofiq, real foydalanuvchi ma'lumotlari (telefon/Telegram ID, do'kon STIR/INN, inspektor audit jurnali) saqlanadigan production serverni **O'zbekiston ichidagi data-markazga** (Uzcloud, mahalliy VPS) joylashtiring.
* SQLite (`FAIRPRICE_DB_PATH=/app/backend/data/fairprice.db`) Docker volume orqali doimiy saqlanadi; yuklama oshganda xuddi shu sxema PostgreSQL + TimescaleDB ga ko'chiriladi.

## 2. Muhit o'zgaruvchilari (`.env`)
```env
DOMAIN=fairprice.uz
# Ko'p rolli inspektor RBAC (admin / senior_inspector / inspector / analyst):
INSPECTOR_USERS_JSON=[{"user":"admin","password_hash":"pbkdf2_sha256$600000$...","role":"admin"},{"user":"analyst1","password_hash":"pbkdf2_sha256$600000$...","role":"analyst"}]
# Yoki bitta asosiy inspektor:
# INSPECTOR_AUTH_USER=inspector
# INSPECTOR_AUTH_PASSWORD_HASH=pbkdf2_sha256$600000$...
GEMINI_API_KEYS=
FAIRPRICE_DB_PATH=/app/backend/data/fairprice.db
TELEGRAM_BOT_TOKEN=
```

Parol xeshini yaratish:
```bash
python -c "from backend.app.inspector_auth import hash_password; print(hash_password('KuchliParol!2026'))"
```

## 3. Ishga tushirish (Docker Compose + HTTPS Caddy)
```bash
docker compose --profile https up -d --build
```

Telegram botni ishga tushirish:
```bash
TELEGRAM_BOT_TOKEN=<token> FAIRPRICE_API_URL=http://127.0.0.1:8000 python -m bot.fairprice_bot
```

## 4. Monitoring va zaxira nusxa
* **Healthcheck:** `GET /health`
* **Prometheus metrikalar:** `GET /health/metrics` (`fairprice_http_requests_total`, `fairprice_http_errors_5xx_total`, `fairprice_http_request_duration_ms_avg`, `fairprice_violations_total`)
* **Kunlik zaxira:** `sqlite3 /app/backend/data/fairprice.db ".backup '/backups/fairprice_$(date +%F).db'"`

## 5. Yangi Production API endpointlar ro'yxati
| Endpoint | Vazifasi | Himoya |
| --- | --- | --- |
| `POST /demo/cases/{id}/decision` | Inspektor ish qarori + lifecycle (`CONFIRMED`/`DISMISSED`/`ESCALATED`) | RBAC (`inspector`, `senior_inspector`, `admin`) |
| `GET /demo/cases/decisions` | Saqlangan qarorlar ro'yxati | `require_inspector_auth` |
| `GET /demo/audit` | O'zgarmas audit jurnali | `require_inspector_auth` |
| `GET /demo/seller-anomalies` | Layer C Isolation Forest sotuvchi anomaliyalari | `require_inspector_auth` |
| `GET /demo/geo-analytics` | Viloyatlar kesimida narx va buzilish xaritasi | `require_inspector_auth` |
| `GET /demo/reports/weekly.xlsx` | Rahbariyat uchun 4 varaqli haftalik Excel hisobot | `require_inspector_auth` |
| `GET /demo/crowd-reports` | Iste'molchilar shikoyatlari navbati | `require_inspector_auth` |
| `POST /seller/discount-check/bulk` | 500 tagacha chegirmani PKM №75 bo'yicha ommaviy tekshirish | Rate-limited |
| `POST /seller/feed/preview` | YML/XML, JSON, CSV do'kon feed'larini (1C/Billz/Regos) moslashtirish | Rate-limited |
| `GET /seller/stores/{id}/verified` | `FairPrice Verified` halollik nishoni | Public |
| `POST /seller/stores/{id}/verify-token` | Do'kon API tokenini tekshirish | `X-Store-Token` |
| `POST /consumer/alerts` / `GET /consumer/alerts` | Narx tushganda bildirishnoma (PriceAlert) | Public |
| `POST /consumer/reports` | Xaridor shikoyati (3+ murojaat → avtomatik inspektor signali) | Public |
| `GET /consumer/baskets` / `POST /consumer/baskets` | Saqlangan oilaviy/haftalik savatlar | Public |
| `POST /consumer/check-receipt` | Chek / peshtaxta narxlarini bozor bilan solishtirish | Public |
