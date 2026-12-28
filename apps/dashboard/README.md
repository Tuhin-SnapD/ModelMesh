# ModelMesh Control Plane Dashboard

Next.js App Router dashboard for ModelMesh (`apps/dashboard`), connecting to the FastAPI control plane (`apps/api`) via `/api/mesh/*`.

## Development

```powershell
pnpm install --frozen-lockfile
pnpm dev
```

Set `MODELMESH_API_URL` (defaults to `http://127.0.0.1:8000`) if the FastAPI server runs on another host or port.
