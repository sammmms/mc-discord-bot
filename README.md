# Minecraft Pterodactyl Discord Bot

Bot Discord ringan berbasis Python untuk mengontrol server Minecraft di panel Pterodactyl:
- `/start` — menyalakan server dan memberi tahu saat sudah siap dimasuki.
- `/stop` — mematikan server secara manual.
- `/restart` — me-restart server.
- `/status` — cek status server (`running`/`offline`), RAM/CPU, daftar player, plus tombol interaktif (**Start**, **Restart**, **Refresh**).
- `/players` — lihat jumlah & daftar player yang sedang online.
- `/ip` — tampilkan alamat server dan versi Minecraft.
- `/say <pesan>` — kirim pesan dari Discord ke chat in-game.
- **Auto-shutdown** — otomatis mematikan server jika tidak ada player selama `IDLE_SHUTDOWN_MINUTES` (default 15 menit, dengan grace period 5 menit setelah server baru menyala).

## Persiapan
1. Buat bot di [Discord Developer Portal](https://discord.com/developers/applications) → ambil **Bot Token**, lalu invite bot ke server Discord dengan scope `bot` dan `applications.commands`.
2. Buat Client API Key di panel Pterodactyl → **Account → API Credentials**.
3. Salin `.env.example` menjadi `.env` dan isi semua kredensial + alamat server:
   ```bash
   cp .env.example .env
   ```

## Menjalankan via Docker (Disarankan di VPS)
```bash
docker compose up -d --build
docker compose logs -f
```

## Menjalankan langsung via Python
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python bot.py
```
