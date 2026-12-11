#!/bin/sh
# Vercel build for the static landing page (Vercel project root: landing/).
# Copies the page into dist/ and points every "Launch application" link at the
# hosted workbench, read from the WORKBENCH_URL environment variable, e.g.
#   WORKBENCH_URL=https://loan-underwriting-demo.onrender.com
# Links open the workbench's sign-in card (?view=signin) directly.
set -eu
cd "$(dirname "$0")"

url="${WORKBENCH_URL:-}"
case "$url" in
  https://*) ;;
  *) echo "Set WORKBENCH_URL to the workbench's https:// address." >&2; exit 1 ;;
esac
case "$url" in
  *\?*) ;;
  *) url="${url%/}/?view=signin" ;;
esac
case "$url" in
  *[\"\'\<\>\ ]*) echo "WORKBENCH_URL has characters a URL should not have." >&2; exit 1 ;;
esac

rm -rf dist
mkdir dist
cp -R index.html main.js styles.css assets dist/
printf 'window.LANDING_CONFIG = {\n  workbenchUrl: "%s",\n};\n' "$url" > dist/landing-config.js
# Also fix the links in the HTML itself, for visitors without JavaScript.
sed "s#http://localhost:8501#${url}#g" index.html > dist/index.html
echo "Landing page built; Launch links open ${url}"
