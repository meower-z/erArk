import { freezeJson, type Json } from "./json.ts";

declare const TYPE: unique symbol;

export type EntityId = string;

export interface GlobalField<T extends Json> {
  readonly kind: "globalField";
  readonly id: string;
  readonly initial: T;
  readonly [TYPE]: (value: T) => T;
}

export interface EntityField<T extends Json> {
  readonly kind: "entityField";
  readonly id: string;
  readonly initial: T;
  readonly [TYPE]: (value: T) => T;
}

export interface GlobalMap<T extends Json> {
  readonly kind: "globalMap";
  readonly id: string;
  readonly [TYPE]: (value: T) => T;
}

export interface EntityMap<T extends Json> {
  readonly kind: "entityMap";
  readonly id: string;
  readonly [TYPE]: (value: T) => T;
}

export interface AnyGlobalField {
  readonly kind: "globalField";
  readonly id: string;
  readonly initial: Json;
  readonly [TYPE]: (value: never) => Json;
}

export interface AnyEntityField {
  readonly kind: "entityField";
  readonly id: string;
  readonly initial: Json;
  readonly [TYPE]: (value: never) => Json;
}

export interface AnyGlobalMap {
  readonly kind: "globalMap";
  readonly id: string;
  readonly [TYPE]: (value: never) => Json;
}

export interface AnyEntityMap {
  readonly kind: "entityMap";
  readonly id: string;
  readonly [TYPE]: (value: never) => Json;
}

export type AnyField = AnyGlobalField | AnyEntityField;
export type AnyMap = AnyGlobalMap | AnyEntityMap;

export interface WatchSentinel {
  readonly kind: "clock" | "roster" | "actions";
}

export const WATCH_CLOCK: WatchSentinel = Object.freeze({ kind: "clock" });
export const WATCH_ROSTER: WatchSentinel = Object.freeze({ kind: "roster" });
export const WATCH_ACTIONS: WatchSentinel = Object.freeze({ kind: "actions" });

export interface AnyIndex {
  readonly kind: "index";
  readonly id: string;
  readonly owner: string;
  readonly sources: readonly WatchTarget[];
}

export type WatchTarget = WatchSentinel | AnyField | AnyMap | AnyIndex;

export interface DirtyChange {
  readonly target: WatchTarget;
  readonly who?: EntityId;
  readonly key?: string;
}

const ID = /^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$/;

export function checkId(id: string, what: string): void {
  if (typeof id !== "string" || !ID.test(id)) throw new TypeError(`${what} id must look like "plugin.name": ${id}`);
}

const PLUGIN = /^[a-z][a-z0-9_]*$/;

export function checkPluginId(id: string): void {
  if (typeof id !== "string" || !PLUGIN.test(id)) throw new TypeError(`bad plugin id: ${id}`);
}

export function checkName(name: string, what: string): void {
  if (typeof name !== "string" || name.length === 0) throw new TypeError(`${what} must be a non-empty string`);
}

export function globalField<T extends Json>(id: string, initial: T): GlobalField<T> {
  checkId(id, "global field");
  return Object.freeze({ kind: "globalField", id, initial: freezeJson(initial) }) as GlobalField<T>;
}

export function entityField<T extends Json>(id: string, initial: T): EntityField<T> {
  checkId(id, "entity field");
  return Object.freeze({ kind: "entityField", id, initial: freezeJson(initial) }) as EntityField<T>;
}

export function globalMap<T extends Json>(id: string): GlobalMap<T> {
  checkId(id, "global map");
  return Object.freeze({ kind: "globalMap", id }) as GlobalMap<T>;
}

export function entityMap<T extends Json>(id: string): EntityMap<T> {
  checkId(id, "entity map");
  return Object.freeze({ kind: "entityMap", id }) as EntityMap<T>;
}
