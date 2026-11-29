# Hosting Pizza Mahal Backend Publicly with a Centralized Database

## Multi-City Centralized Database Architecture
- **Centralized PostgreSQL (`DATABASE_URL`):** Connect any managed PostgreSQL database (**Neon**, **Supabase**, **Render Postgres**, or **Railway Postgres**).
  - All menu items, `Rs.` prices, branch info, orders, and **uploaded brand logos** (`brand_assets` table) are stored directly in PostgreSQL.
  - When `DATABASE_URL` is unset locally, the server automatically falls back to local **SQLite WAL** (`backend/data/pizza_mahal.db`).
- **Real-Time & Refresh Sync:**
  - Every dashboard save updates the central database immediately, increments `snapshot.version`, and broadcasts over WebSocket (`/ws/menu`).
  - Client apps in any city connect to your public HTTPS URL, fetch fresh data (`Cache-Control: no-store`) on launch, foreground resume, and **Refresh Menu**, and receive instant updates over WebSocket.

## Option 1: Permanent 24/7 Cloud Hosting (Render + Centralized Postgres)
1. Push `backend/` to a private Git repo.
2. On **Render**, deploy from `backend/render.yaml` (provisions both the `pizza-mahal-backend` web service and `pizza-mahal-db` PostgreSQL database automatically).
   - Or attach an existing **Neon** / **Supabase** connection string to `DATABASE_URL`.
3. Set your private environment variables in the cloud dashboard:
   - `PIZZA_MAHAL_ADMIN_PASSWORD` = strong private owner password
   - `PIZZA_MAHAL_ADMIN_SECRET` = random 64-char hex string
   - `PIZZA_MAHAL_ADMIN_PATH` = secret path (e.g. `/owner-vault-9482`)
4. Put your public HTTPS URL (e.g. `https://pizza-mahal-backend.onrender.com`) in `mobile/app.json` → `expo.extra.apiUrl`.
5. Build the release/preview APK once:
   ```powershell
   cd mobile
   eas build -p android --profile preview
   ```
6. Manage menus, prices, and logos from `https://pizza-mahal-backend.onrender.com/owner-vault-9482` — changes appear on all customer phones across all cities without rebuilding the APK.
