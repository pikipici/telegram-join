
# Telegram Proof Approval Bot (Docker)

Alur:
1) User menekan **Start** → bot kirim gambar + tombol **Join Sekarang**
2) User menekan **Join Sekarang** → bot kirim **instruksi pembayaran**
3) User kirim **foto bukti transfer**
4) Bot kirim bukti ke **admin** dengan tombol **Approve/Tolak**
5) Admin **Approve** → bot kirim **tautan undangan grup** ke user (pakai `INVITE_LINK` atau membuat link dari `TARGET_GROUP_ID`)
   Admin **Tolak** → bot kirim pesan *"pembayaran ditolak"* ke user

## Jalankan dengan Docker
1. `cp .env.example .env` lalu isi:
   - `BOT_TOKEN` dari @BotFather
   - `ADMIN_IDS` berupa angka user id admin (pisahkan koma)
   - `INVITE_LINK` **atau** `TARGET_GROUP_ID` (opsional)
2. `docker compose up -d --build`
3. `docker compose logs -f`

## Catatan
- Jika memakai `TARGET_GROUP_ID`, pastikan bot **admin** di grup tersebut.
- Database SQLite disimpan di volume `./data/payments.db`.
- Teks mendukung Markdown.
