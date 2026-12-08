// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 Chethan Dandebala Venkatarama
// Loads an installed npm package the ways its users will, and checks that each way answers:
// `import`; `require`, which must see the same names (not for a package whose package.json
// says "type": "module"); and, when it has one, the browser build under /web, started through
// its default export with `fetch` stood in by a read of the file it asks for, which must
// have every name that `import` has. A package needs at least one named export. No browser
// and no bundler runs here. Run from a folder that has the package in node_modules:
// node smoke.mjs <package-name>

import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const [name] = process.argv.slice(2);
const require = createRequire(import.meta.url);
const pkg = JSON.parse(readFileSync(new URL(`./node_modules/${name}/package.json`, import.meta.url), "utf8"));

// "default" and, since Node 23, "module.exports" are how Node shows a CommonJS module to import.
const namesOf = (mod) => Object.keys(mod).filter((key) => key !== "default" && key !== "module.exports").sort();

function check(how, mod) {
  const names = namesOf(mod);
  if (names.length === 0) throw new Error(`${how}: ${name} has no named exports`);
  if (typeof mod.version === "function" && mod.version() !== pkg.version) {
    throw new Error(`${how}: version() gives ${mod.version()}, package.json says ${pkg.version}`);
  }
  console.log(`${how}: ${names.length} exports`);
  return names;
}

const imported = check("import", await import(name));
if (pkg.type !== "module") {
  const required = check("require", require(name));
  if (imported.join() !== required.join()) {
    throw new Error(`import sees ${imported.length} names and require ${required.length}: import { name } would fail`);
  }
}
if (pkg.exports?.["./web"]) {
  const web = await import(`${name}/web`);
  const asked = [];
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (input) => {
    asked.push(String(input));
    const bytes = readFileSync(fileURLToPath(new URL(String(input))));
    return new Response(bytes, { headers: { "content-type": "application/wasm" } });
  };
  try {
    await web.default();
  } finally {
    globalThis.fetch = realFetch;
  }
  if (asked.length !== 1 || !asked[0].endsWith("_bg.wasm")) {
    throw new Error(`browser build: expected one request for its .wasm file, saw ${JSON.stringify(asked)}`);
  }
  const inBrowser = new Set(check("browser build", web));
  const missing = imported.filter((key) => !inBrowser.has(key));
  if (missing.length > 0) throw new Error(`browser build: it lacks ${missing.join(", ")}`);
}
console.log(`${name} ${pkg.version} loads`);
