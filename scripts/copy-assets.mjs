import { copyFile } from "node:fs/promises";

await copyFile("node_modules/htmx.org/dist/htmx.min.js", "static/dist/htmx.min.js");
