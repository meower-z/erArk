import assert from "node:assert/strict";
import test from "node:test";
import { runBoundaryCheck } from "./boundaries.ts";

const has = (violations: readonly string[], ...parts: readonly string[]) =>
  violations.some((v) => parts.every((p) => v.includes(p)));

function virtualWorkspacePackages(): Record<string, string> {
  const files: Record<string, string> = {};
  for (const name of ["base", "kernel", "protocol", "session", "web-kit"]) {
    files[`node_modules/@erark/${name}/package.json`] = JSON.stringify({
      name: `@erark/${name}`,
      type: "module",
      exports: { ".": "./index.ts" },
    });
    files[`node_modules/@erark/${name}/index.ts`] = `export * from "../../../packages/${name}/src/index.ts";\n`;
  }
  return files;
}

function virtualPluginPkg(name: string, opts: { readonly shared?: boolean; readonly web?: boolean } = {}) {
  const exportsMap: Record<string, string> = { ".": "./index.ts" };
  const files: Record<string, string> = {
    [`node_modules/@erark/plugin-${name}/index.ts`]: `export * from "../../../plugins/${name}/index.ts";\n`,
  };
  if (opts.shared) {
    exportsMap["./shared"] = "./shared.ts";
    files[`node_modules/@erark/plugin-${name}/shared.ts`] = `export * from "../../../plugins/${name}/shared.ts";\n`;
  }
  if (opts.web) {
    exportsMap["./web"] = "./web.tsx";
    files[`node_modules/@erark/plugin-${name}/web.tsx`] = `export * from "../../../plugins/${name}/web.tsx";\n`;
  }
  files[`node_modules/@erark/plugin-${name}/package.json`] = JSON.stringify({
    name: `@erark/plugin-${name}`,
    type: "module",
    exports: exportsMap,
  });
  return files;
}

test("repository satisfies all static architecture boundaries", () => {
  assert.deepEqual(runBoundaryCheck(), []);
});

test("boundary guard catches package and cross-target relative import violations", () => {
  const violations = runBoundaryCheck({
    ...virtualWorkspacePackages(),
    "packages/kernel/src/index.ts": [
      `import { readFileSync } from "node:fs";`,
      `import { definePlugin } from "../../base/src/index.ts";`,
      `export { readFileSync, definePlugin };`,
    ].join("\n"),
    "packages/session/src/index.ts": `import { alphaPlugin } from "@erark/plugin-alpha";\nexport { alphaPlugin };\n`,
    "plugins/alpha/helper.ts": `export const h = 1;\n`,
    "plugins/alpha/test/fixture.ts": `export const f = 1;\n`,
    "plugins/alpha/index.ts": [
      `import { definePlugin } from "@erark/base";`,
      `import { f } from "./test/fixture.ts";`,
      `export const alphaPlugin = definePlugin({ id: "alpha" });`,
      `export const used = f;`,
    ].join("\n"),
    "plugins/alpha/web.tsx": [
      `import { definePlugin } from "@erark/base";`,
      `import { entityField } from "@erark/kernel";`,
      `import { h } from "./helper";`,
      `import { alphaPlugin } from "./index";`,
      `export const alphaWebPlugin = definePlugin({ id: "alpha" });`,
      `export const bad = [entityField, h, alphaPlugin];`,
    ].join("\n"),
  });
  for (const [file, msg] of [
    ["packages/kernel/src/index.ts", 'forbidden import "node:fs"'],
    ["packages/kernel/src/index.ts", "escapes unit boundary"],
    ["packages/session/src/index.ts", 'forbidden import "@erark/plugin-alpha"'],
    ["plugins/alpha/index.ts", "targets non-production file"],
    ["plugins/alpha/web.tsx", 'forbidden import "@erark/kernel"'],
    ["plugins/alpha/web.tsx", 'cross-target relative import "./helper"'],
    ["plugins/alpha/web.tsx", 'cross-target relative import "./index"'],
  ] as const) {
    assert.ok(has(violations, file, msg));
  }
});

test("boundary guard checks all definePlugin calls, literal properties, and server-only shared deps", () => {
  const violations = runBoundaryCheck({
    ...virtualWorkspacePackages(),
    ...virtualPluginPkg("srvonly", { shared: true }),
    ...virtualPluginPkg("consumer", { web: true }),
    "plugins/srvonly/shared.ts": `export const TAG = "ok";\n`,
    "plugins/srvonly/index.ts": [
      `import { definePlugin } from "@erark/base";`,
      `export const srvonlyPlugin = definePlugin({ id: "srvonly" });`,
    ].join("\n"),
    "plugins/consumer/index.ts": [
      `import { definePlugin } from "@erark/base";`,
      `export const consumerPlugin = definePlugin({ id: "consumer" });`,
    ].join("\n"),
    "plugins/consumer/web.tsx": [
      `import { definePlugin } from "@erark/base";`,
      `import { TAG } from "@erark/plugin-srvonly/shared";`,
      `export const consumerWebPlugin = definePlugin({ id: "consumer" });`,
      `export const tag = TAG;`,
    ].join("\n"),
    "plugins/shorthand/index.ts": [
      `import { definePlugin } from "@erark/base";`,
      `const requires: readonly never[] = [];`,
      `const opts = {};`,
      `export const first = definePlugin({ id: "shorthand" });`,
      `export const second = definePlugin({ id: "shorthand", requires, ...opts });`,
    ].join("\n"),
  });
  assert.ok(has(violations, "plugins/consumer/index.ts", 'imports plugin "srvonly" without listing it in requires'));
  assert.ok(!has(violations, "plugins/consumer/web.tsx", "srvonly"));
  assert.ok(has(violations, "plugins/shorthand/index.ts", "must not use spread"));
  assert.ok(has(violations, "plugins/shorthand/index.ts", "definePlugin requires must use explicit literal"));
});

test("boundary guard bans exporting kernel descriptors from plugin entrypoints while allowing internal modules", () => {
  const violations = runBoundaryCheck({
    ...virtualWorkspacePackages(),
    "plugins/leak/fields.ts": [
      `import { globalField } from "@erark/kernel";`,
      `export const INTERNAL_FIELD = globalField("leak.internal", 0);`,
    ].join("\n"),
    "plugins/leak/shared.ts": [
      `import type { EntityField } from "@erark/kernel";`,
      `export type SharedLeak = EntityField<string>;`,
    ].join("\n"),
    "plugins/leak/index.ts": [
      `import { contribute, definePlugin, definePoint, type OwnedContribution, type Point } from "@erark/base";`,
      `import { entityField, entityMap, globalField, globalMap, type EntityField, type EntityMap, type GlobalField, type GlobalMap } from "@erark/kernel";`,
      `import { FIELDS } from "@erark/session";`,
      `import { INTERNAL_FIELD } from "./fields.ts";`,
      `const f1 = globalField("leak.g", 0);`,
      `const f2 = entityField("leak.e", "");`,
      `const m1 = globalMap<number>("leak.gm");`,
      `const m2 = entityMap<string>("leak.em");`,
      `export const directField = f1;`,
      `export const directMap = m1;`,
      `export const wrapped = { nested: [f2] as const };`,
      `export function returned() { return m2; }`,
      `export type LeakedAlias = GlobalMap<number>;`,
      `export const baseContribution = contribute(FIELDS, "leak.g", f1);`,
      `export const basePoint: Point<GlobalField<number>> = definePoint("leak.pt");`,
      `export type BaseOwned = OwnedContribution<EntityMap<string>>;`,
      `export type BasePointType = Point<EntityField<string>>;`,
      `export const leakPlugin = definePlugin({ id: "leak", contributions: [contribute(FIELDS, "leak.internal", INTERNAL_FIELD)] });`,
    ].join("\n"),
  });
  for (const name of [
    "directField",
    "directMap",
    "wrapped",
    "returned",
    "LeakedAlias",
    "baseContribution",
    "basePoint",
    "BaseOwned",
    "BasePointType",
  ]) {
    assert.ok(
      violations.some((v) => v.includes(`export "${name}"`)),
      `expected descriptor leak violation for "${name}", got: ${violations.join("; ")}`,
    );
  }
  assert.ok(!violations.some((v) => v.includes("plugins/leak/fields.ts")));
  assert.equal(
    violations.filter((v) => v.includes("plugins/leak/shared.ts") && v.includes('export "SharedLeak"')).length,
    1,
  );
});

test("boundary guard catches server/web plugin registry mismatches without depending on real plugins", () => {
  const violations = runBoundaryCheck({
    ...virtualWorkspacePackages(),
    ...virtualPluginPkg("alpha", { web: true }),
    "plugins/alpha/index.ts": `import { definePlugin } from "@erark/base";\nexport const alphaPlugin = definePlugin({ id: "alpha" });\n`,
    "plugins/alpha/web.tsx": `import { definePlugin } from "@erark/base";\nexport const alphaWebPlugin = definePlugin({ id: "alpha" });\n`,
    "apps/server/src/plugins.ts": [
      `import type { PluginDef } from "@erark/base";`,
      `import { alphaPlugin } from "@erark/plugin-alpha";`,
      `export const plugins: readonly PluginDef[] = [alphaPlugin];`,
    ].join("\n"),
    "apps/web/src/plugins.ts": `import type { PluginDef } from "@erark/base";\nexport const plugins: readonly PluginDef[] = [];\n`,
    "config/plugins.json": JSON.stringify({ enabled: ["alpha", "ghost"] }),
  });
  assert.ok(violations.some((v) => v.includes('apps/web/src/plugins.ts: missing web plugin "alpha"')));
  assert.ok(violations.some((v) => v.includes('config/plugins.json: enabled plugin "ghost"')));
  assert.ok(!violations.some((v) => v.includes('missing plugin "alpha"')));
});

test("boundary guard catches generic, indexed-access, conditional, default type-param, and mapped descriptor leaks", () => {
  const violations = runBoundaryCheck({
    ...virtualWorkspacePackages(),
    "plugins/genleak/index.ts": [
      `import { definePlugin } from "@erark/base";`,
      `import { entityField, globalMap } from "@erark/kernel";`,
      `const hidden = entityField("genleak.hidden", 0);`,
      `const hiddenMap = globalMap<string>("genleak.map");`,
      `const lookup = { fg: hidden, label: "ok" };`,
      `export function getLookup<K extends keyof typeof lookup>(key: K) { return lookup[key]; }`,
      `export type IndexedAlias<K extends keyof typeof lookup> = (typeof lookup)[K];`,
      `export function readCond<T extends boolean>(raw: T): T extends true ? typeof hidden : number;`,
      `export function readCond(raw: boolean) { return raw ? hidden : hidden.initial; }`,
      `export type CondAlias<T> = T extends true ? number : typeof hiddenMap;`,
      `export type DefaultParam<T = typeof hidden> = { value: T };`,
      `export type UnusedDefault<T = typeof hiddenMap> = { ok: true };`,
      `export function fnDefault<T = typeof hidden>(x?: T): T | undefined { return x; }`,
      `export interface IfaceDefault<T = typeof hidden> { value: T; }`,
      `export function isHidden(x: unknown): x is typeof hidden { return x === hidden; }`,
      `export type DirectMapped<K extends string> = { [P in K]: typeof hidden };`,
      `export type RecordMapped<K extends string> = Record<K, typeof hiddenMap>;`,
      `export class SubMap extends Map<string, typeof hidden> {}`,
      `export const safeInitial = () => hidden.initial;`,
      `export type SafeKey = keyof typeof lookup;`,
      `export type SafeIndexed = (typeof hidden)["initial"];`,
      `export type SafeOmit = Omit<{ a: number; b: typeof hidden }, "b">;`,
      `interface InternalBox<T = typeof hidden> { value: T }`,
      `export const safeBox: InternalBox<number> = { value: 1 };`,
      `export const genleakPlugin = definePlugin({ id: "genleak" });`,
    ].join("\n"),
  });
  for (const name of [
    "getLookup",
    "IndexedAlias",
    "readCond",
    "CondAlias",
    "DefaultParam",
    "UnusedDefault",
    "fnDefault",
    "IfaceDefault",
    "isHidden",
    "DirectMapped",
    "RecordMapped",
    "SubMap",
  ]) {
    assert.ok(
      violations.some((v) => v.includes(`export "${name}"`)),
      `expected descriptor leak violation for "${name}", got: ${violations.join("; ")}`,
    );
  }
  for (const safe of ["safeInitial", "SafeKey", "SafeIndexed", "SafeOmit", "safeBox", "genleakPlugin"]) {
    assert.ok(
      !violations.some((v) => v.includes(`export "${safe}"`)),
      `unexpected violation for safe export "${safe}": ${violations.join("; ")}`,
    );
  }
});

test("boundary guard rejects duplicate plugin instances and mismatched requires/registry references", () => {
  const dupViolations = runBoundaryCheck({
    ...virtualWorkspacePackages(),
    ...virtualPluginPkg("alpha"),
    ...virtualPluginPkg("beta"),
    ...virtualPluginPkg("gamma"),
    "plugins/alpha/index.ts": [
      `import { definePlugin } from "@erark/base";`,
      `export const alpha = definePlugin({ id: "alpha" });`,
      `export const alt = definePlugin({ id: "alpha" });`,
    ].join("\n"),
    "plugins/beta/index.ts": [
      `import { definePlugin } from "@erark/base";`,
      `import { alt as alpha } from "@erark/plugin-alpha";`,
      `export const beta = definePlugin({ id: "beta", requires: [alpha] });`,
    ].join("\n"),
    "plugins/gamma/helper.ts": [
      `import { definePlugin } from "@erark/base";`,
      `export const extra = definePlugin({ id: "gamma" });`,
    ].join("\n"),
    "plugins/gamma/index.ts": [
      `import { definePlugin } from "@erark/base";`,
      `import { extra } from "./helper.ts";`,
      `const make = () => definePlugin({ id: "gamma" });`,
      `export const gamma = make();`,
      `export const reused = extra;`,
    ].join("\n"),
    "apps/server/src/plugins.ts": [
      `import type { PluginDef } from "@erark/base";`,
      `import { alpha } from "@erark/plugin-alpha";`,
      `import { beta } from "@erark/plugin-beta";`,
      `import { gamma } from "@erark/plugin-gamma";`,
      `export const plugins: readonly PluginDef[] = [alpha, beta, gamma];`,
    ].join("\n"),
  });
  assert.ok(has(dupViolations, "plugins/alpha/index.ts", "expected exactly one definePlugin()"));
  assert.ok(has(dupViolations, "plugins/beta/index.ts", 'does not match registered plugin instance of "alpha"'));
  assert.ok(has(dupViolations, "plugins/gamma/helper.ts", "definePlugin() is only allowed in plugin"));
  assert.ok(has(dupViolations, "plugins/gamma/index.ts", "must be initialized by a top-level const"));

  const validViolations = runBoundaryCheck({
    ...virtualWorkspacePackages(),
    ...virtualPluginPkg("alpha"),
    ...virtualPluginPkg("beta"),
    "plugins/alpha/index.ts": [
      `import { definePlugin, type PluginDef } from "@erark/base";`,
      `export const safeAction = { id: "talk", label: "Talk" };`,
      `export const readId = (p: PluginDef) => p.id;`,
      `export const alpha: PluginDef = definePlugin({ id: "alpha" });`,
    ].join("\n"),
    "plugins/beta/index.ts": [
      `import { definePlugin } from "@erark/base";`,
      `import { alpha } from "@erark/plugin-alpha";`,
      `export const beta = definePlugin({ id: "beta", requires: [alpha] });`,
    ].join("\n"),
    "apps/server/src/plugins.ts": [
      `import type { PluginDef } from "@erark/base";`,
      `import { alpha } from "@erark/plugin-alpha";`,
      `import { beta } from "@erark/plugin-beta";`,
      `export const plugins: readonly PluginDef[] = [alpha, beta];`,
    ].join("\n"),
    "config/plugins.json": JSON.stringify({ enabled: ["alpha", "beta"] }),
  });
  assert.deepEqual(validViolations, []);
});

test("boundary guard catches generic mapped alias, Record, and inferred mapped descriptor leaks", () => {
  const violations = runBoundaryCheck({
    ...virtualWorkspacePackages(),
    "plugins/mapleak/index.ts": [
      `import { definePlugin } from "@erark/base";`,
      `import { entityField } from "@erark/kernel";`,
      `export const mapleak = definePlugin({ id: "mapleak" });`,
      `const secret = entityField<number>("mapleak.secret", 42);`,
      `type Table<V, K extends string> = { [P in K]: V };`,
      `function mk<V, K extends string>(_v: V, _k: K): { [P in K]: V } { return {} as { [P in K]: V }; }`,
      `export type Public<K extends string> = Table<typeof secret, K>;`,
      `export function fields<K extends "x" | "y">(_key: K): Public<K> { return { x: secret, y: secret }; }`,
      `export type RecLeak<K extends string> = Record<K, typeof secret>;`,
      `export function inferredMapped<K extends "x" | "y">(k: K) { return mk(secret, k); }`,
      `export type BadOmit = Omit<{ a: number; b: typeof secret }, "a">;`,
      `export type BadPick = Pick<{ a: number; b: typeof secret }, "b">;`,
      `export type BadRecord = Record<"x", typeof secret>;`,
      `export type MappedMix<K extends string> = { [P in "a" | K]: P extends "a" ? number : typeof secret };`,
      `interface InternalBox<T = typeof secret> { value: T }`,
      `export type SafeMappedBox<K extends string> = { [P in K]: InternalBox<number> };`,
      `export type SafeTableOmit<K extends string> = Table<Omit<{ a: number; b: typeof secret }, "b">, K>;`,
    ].join("\n"),
  });
  for (const name of [
    "Public",
    "fields",
    "RecLeak",
    "inferredMapped",
    "BadOmit",
    "BadPick",
    "BadRecord",
    "MappedMix",
  ]) {
    assert.ok(
      violations.some((v) => v.includes(`export "${name}"`) && v.includes("leaks forbidden descriptor")),
      `expected leak violation for "${name}", got: ${violations.join("; ")}`,
    );
  }
  for (const safe of ["SafeMappedBox", "SafeTableOmit", "mapleak"]) {
    assert.ok(
      !violations.some((v) => v.includes(`export "${safe}"`)),
      `unexpected violation for safe export "${safe}": ${violations.join("; ")}`,
    );
  }
});

test("boundary guard rejects aliased/indirect definePlugin calls, PluginDef helpers, and re-exported plugins", () => {
  const violations = runBoundaryCheck({
    ...virtualWorkspacePackages(),
    ...virtualPluginPkg("alpha"),
    ...virtualPluginPkg("beta"),
    ...virtualPluginPkg("gamma"),
    "plugins/alpha/index.ts": [
      `import { definePlugin } from "@erark/base";`,
      `export const alpha = definePlugin({ id: "alpha" });`,
      `const make = definePlugin;`,
      `export const aliased = make({ id: "alpha" });`,
      `export const indirect = (0, definePlugin)({ id: "alpha" });`,
    ].join("\n"),
    "plugins/beta/index.ts": [
      `import { definePlugin } from "@erark/base";`,
      `import { alpha } from "@erark/plugin-alpha";`,
      `export const beta = definePlugin({ id: "beta", requires: [alpha] });`,
      `export { alpha };`,
    ].join("\n"),
    "plugins/gamma/helper.ts": [
      `import type { PluginDef } from "@erark/base";`,
      `export function makePlugin(): PluginDef { return { id: "gamma" }; }`,
    ].join("\n"),
    "plugins/gamma/index.ts": [
      `import { definePlugin } from "@erark/base";`,
      `import { makePlugin } from "./helper.ts";`,
      `export const gamma = definePlugin({ id: "gamma" });`,
      `export const fromHelper = makePlugin();`,
    ].join("\n"),
    "apps/server/src/plugins.ts": [
      `import type { PluginDef } from "@erark/base";`,
      `import { alpha } from "@erark/plugin-alpha";`,
      `import { beta } from "@erark/plugin-beta";`,
      `import { gamma } from "@erark/plugin-gamma";`,
      `export const plugins: readonly PluginDef[] = [alpha, beta, gamma];`,
    ].join("\n"),
  });
  for (const check of [
    ["plugins/alpha/index.ts", "definePlugin must be called directly"],
    ["plugins/alpha/index.ts", "produces non-canonical PluginDef"],
    ["plugins/alpha/index.ts", 'export "aliased" exposes non-canonical PluginDef'],
    ["plugins/alpha/index.ts", 'export "indirect" exposes non-canonical PluginDef'],
    ["plugins/beta/index.ts", 'export "alpha" exposes non-canonical PluginDef'],
    ["plugins/gamma/helper.ts", 'export "makePlugin" exposes non-canonical PluginDef'],
    ["plugins/gamma/index.ts", 'export "fromHelper" exposes non-canonical PluginDef'],
  ] as const) {
    assert.ok(
      violations.some((v) => v.includes(check[0]) && v.includes(check[1])),
      `expected violation matching ${check.join(" / ")}, got: ${violations.join("; ")}`,
    );
  }
});
