import { copyFile } from "node:fs/promises";
import { build } from "esbuild";

await Promise.all([
  build({ entryPoints: ["static/src/sql.js", "static/src/icons.js"], bundle: true, minify: true, outdir: "static/dist" }),
  copyFile("node_modules/@fontsource-variable/inter/files/inter-latin-wght-normal.woff2", "static/dist/inter.woff2"),
  copyFile("node_modules/htmx.org/dist/htmx.min.js", "static/dist/htmx.min.js"),
  copyFile("node_modules/chart.js/dist/chart.umd.js", "static/dist/chart.umd.js"),
  copyFile("node_modules/chart.js/dist/chart.umd.js.map", "static/dist/chart.umd.js.map"),
]);
