// Renders a pstack statechart .mmd to an .svg beside it, with the
// breaks / mayBreak / bugPath marks from pstack's references/render.md.
import { readFileSync, writeFileSync } from "node:fs";
import { execSync } from "node:child_process";
import { pathToFileURL } from "node:url";

const root = execSync("git rev-parse --show-toplevel").toString().trim();
const { render } = await import(pathToFileURL(`${root}/.tools/pele/node_modules/pele/dist/pele.js`).href);

const css = `<style>
.pele { --pele-bg: #ffffff; --pele-fg: #1c1c1c; --pele-muted: #656565; --pele-line: #808080;
  --pele-surface: #fcfcfc; --pele-surface-alt: #f1f1f1; --pele-border: #c9c9c9; }
.pele .breaks rect { fill: #ffecee !important; stroke: #e72e3b !important; stroke-width: 2.5px !important; }
.pele .breaks text { fill: #cd2834 !important; }
.pele .mayBreak rect { fill: #fff3e6 !important; stroke: #e8730c !important; stroke-width: 2.5px !important; }
.pele .mayBreak text { fill: #b85a06 !important; }
.pele .bugPath rect { stroke: #1680f3 !important; stroke-width: 2.5px !important; }
</style>`;

for (const file of process.argv.slice(2)) {
  const { svg } = render(readFileSync(file, "utf8"), { limit: 1_000_000, outputLimit: 8_000_000, maxEdges: 10_000 });
  writeFileSync(file.replace(/\.mmd$/, ".svg"), svg.replace(/(<svg[^>]*>)/, `$1${css}`));
}
