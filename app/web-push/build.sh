#!/usr/bin/env bash
# Rebuilds public/webpush.js and public/firebase-messaging-sw.js (only needed if the files in this folder change).
# Needs Node. Run from this folder:  bash build.sh
set -e
mkdir -p .tmp && cd .tmp && npm init -y >/dev/null && npm i firebase esbuild --no-audit --no-fund
npx esbuild ../webpush.src.js --bundle --format=esm --minify --target=es2020 --outfile=../../public/webpush.js
echo "importScripts('/push-config.js');" > sw-head.js
npx esbuild ../sw.src.js --bundle --format=iife --minify --target=es2020 --outfile=sw-body.js
cat sw-head.js sw-body.js > ../../public/firebase-messaging-sw.js
cd .. && rm -rf .tmp
