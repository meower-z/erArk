import assert from "node:assert/strict";
import test from "node:test";
import { runBoundaryCheck } from "./boundaries.ts";

test("repository satisfies all static architecture boundaries", () => {
  assert.deepEqual(runBoundaryCheck(), []);
});

test("boundary guard catches package import fence violations", () => {
  const violations = runBoundaryCheck({
    "packages/kernel/src/index.ts": `import { readFileSync } from "node:fs";\nimport { definePlugin } from "../../base/src/index.ts";\nexport { readFileSync, definePlugin };\n`,
    "packages/session/src/index.ts": `import { worldPlugin } from "@erark/plugin-world";\nexport { worldPlugin };\n`,
    "plugins/world/web.tsx": `import { entityField } from "@erark/kernel";\nexport const bad = entityField;\n`,
  });
  assert.ok(
    violations.some((v) => v.includes("packages/kernel/src/index.ts") && v.includes('forbidden import "node:fs"')),
  );
  assert.ok(violations.some((v) => v.includes("packages/kernel/src/index.ts") && v.includes("escapes unit boundary")));
  assert.ok(
    violations.some(
      (v) => v.includes("packages/session/src/index.ts") && v.includes('forbidden import "@erark/plugin-world"'),
    ),
  );
  assert.ok(
    violations.some((v) => v.includes("plugins/world/web.tsx") && v.includes('forbidden import "@erark/kernel"')),
  );
});

test("boundary guard catches plugin requires fence violations", () => {
  const violations = runBoundaryCheck({
    "plugins/world/index.ts": [
      `import { definePlugin } from "@erark/base";`,
      `import { helper } from "@erark/plugin-other";`,
      `export const worldPlugin = definePlugin({ id: "world" });`,
      `export const label = helper;`,
    ].join("\n"),
    "plugins/world/web.tsx": [
      `import { definePlugin } from "@erark/base";`,
      `import { Badge } from "@erark/plugin-other/web";`,
      `export const worldWebPlugin = definePlugin({ id: "world" });`,
      `export const view = Badge;`,
    ].join("\n"),
  });
  assert.ok(
    violations.some(
      (v) =>
        v.includes("plugins/world/index.ts") && v.includes('imports plugin "other" without listing it in requires'),
    ),
  );
  assert.ok(
    violations.some(
      (v) => v.includes("plugins/world/web.tsx") && v.includes('imports plugin "other" without listing it in requires'),
    ),
  );
});

test("boundary guard bans exporting GlobalField, EntityField, GlobalMap, and EntityMap by resolved type", () => {
  const violations = runBoundaryCheck({
    "plugins/world/index.ts": [
      `import { definePlugin } from "@erark/base";`,
      `import { entityField, entityMap, globalField, globalMap, type GlobalMap } from "@erark/kernel";`,
      `const f1 = globalField("world.g", 0);`,
      `const f2 = entityField("world.e", "");`,
      `const m1 = globalMap<number>("world.gm");`,
      `const m2 = entityMap<string>("world.em");`,
      `export const directField = f1;`,
      `export const directMap = m1;`,
      `export const wrapped = { nested: [f2] as const };`,
      `export function returned() { return m2; }`,
      `export type LeakedAlias = GlobalMap<number>;`,
      `export const worldPlugin = definePlugin({ id: "world" });`,
    ].join("\n"),
  });
  assert.ok(violations.some((v) => v.includes('export "directField"')));
  assert.ok(violations.some((v) => v.includes('export "directMap"')));
  assert.ok(violations.some((v) => v.includes('export "wrapped"')));
  assert.ok(violations.some((v) => v.includes('export "returned"')));
  assert.ok(violations.some((v) => v.includes('export "LeakedAlias"')));
});

test("boundary guard catches server/web plugin registry mismatches", () => {
  const violations = runBoundaryCheck({
    "apps/web/src/plugins.ts": `import type { PluginDef } from "@erark/base";\nexport const plugins: readonly PluginDef[] = [];\n`,
    "config/plugins.json": JSON.stringify({ enabled: ["world", "ghost"] }),
  });
  assert.ok(violations.some((v) => v.includes('apps/web/src/plugins.ts: missing web plugin "world"')));
  assert.ok(violations.some((v) => v.includes('config/plugins.json: enabled plugin "ghost"')));
});
