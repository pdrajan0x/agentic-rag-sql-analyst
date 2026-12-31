import { copyFile } from "node:fs/promises";

await Promise.all([
  copyFile("node_modules/htmx.org/dist/htmx.min.js", "static/dist/htmx.min.js"),
  copyFile("node_modules/chart.js/dist/chart.umd.js", "static/dist/chart.umd.js"),
  copyFile("node_modules/chart.js/dist/chart.umd.js.map", "static/dist/chart.umd.js.map"),
]);
