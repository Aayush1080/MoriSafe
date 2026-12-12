MoriSafe permanent address (Cloudflare Worker)
==============================================
deploy-edge.bat   puts the Worker on your free Cloudflare account and writes morisafe-edge.txt
worker.js         the Worker itself (a small program that forwards every request to the tablet)
wrangler.toml     its settings (the deploy script fills in the storage id)

morisafe-edge.txt contains the shared key. Copy it to the tablet's Download folder, run edge-setup.sh there, then delete it.
