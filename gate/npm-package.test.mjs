import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { cpSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { basename, join } from "node:path";
import test from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import * as tar from "tar";

test("reusing npm/ ships only the archive resolved by the package entry point", async (t) => {
  const repo = fileURLToPath(new URL("../", import.meta.url));
  const scratch = join(repo, "gate", ".scratch");
  mkdirSync(scratch, { recursive: true });
  const root = mkdtempSync(join(scratch, "package-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));

  for (const file of [
    "scripts/build-npm-package.mjs", "scripts/worker-template.mjs",
    "gate/glue.py", "npm/package.json", "npm/index.mjs", "LICENSE",
  ]) {
    cpSync(join(repo, file), join(root, file));
  }
  // Only the archive selection matters here, not table introspection or Pyodide.
  writeFileSync(join(root, "scripts/dump-tables.py"), 'print("{}")\n');
  mkdirSync(join(root, "gate/.scratch"));
  mkdirSync(join(root, "pineforge_codegen"));
  await tar.create({
    cwd: root, gzip: true, file: join(root, "gate/.scratch/pineforge_codegen.tar.gz"),
  }, ["pineforge_codegen"]);

  // Build a historical release and then the checkout's release in the same directory.
  for (const codegen of ["1.0.0", readFileSync(join(repo, "VERSION"), "utf8").trim()]) {
    writeFileSync(join(root, "VERSION"), codegen);
    writeFileSync(join(root, "release.json"), JSON.stringify({ codegen }));
    execFileSync(process.execPath, ["scripts/build-npm-package.mjs"], { cwd: root });
  }
  const cwd = join(root, "npm");
  const { archivePath } = await import(pathToFileURL(join(cwd, "index.mjs")));
  const [pack] = JSON.parse(execFileSync("npm", ["pack", "--dry-run", "--json"], { cwd }));
  const archives = pack.files.map(({ path }) => path).filter((path) => path.endsWith(".tar.gz"));
  assert.deepEqual(archives, [basename(archivePath)]);
});
