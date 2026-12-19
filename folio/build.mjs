import { build } from "esbuild";
import { copyFile } from "node:fs/promises";
await build({
  entryPoints: ["src/main.tsx", "src/style.css"],
  outdir: "dist",
  bundle: true,
  minify: true,
  loader: { ".woff2": "file" },
  define: { "process.env.NODE_ENV": '"production"' },
  jsx: "automatic",
  target: "es2022",
});
await copyFile("index.html", "dist/index.html");
