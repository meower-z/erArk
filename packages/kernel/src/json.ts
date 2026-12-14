export type Json = null | boolean | number | string | readonly Json[] | { readonly [key: string]: Json };

const FROZEN = new WeakSet<object>();

export function freezeJson<T extends Json>(value: T): T {
  return copy(value, "$", new Set()) as T;
}

function copy(value: unknown, path: string, stack: Set<object>): Json {
  if (value === null || typeof value === "boolean" || typeof value === "string") return value;
  if (typeof value === "number") {
    if (!Number.isFinite(value)) throw new TypeError(`${path}: non-finite number ${value}`);
    return value === 0 ? 0 : value;
  }
  if (typeof value !== "object") throw new TypeError(`${path}: ${typeof value} is not JSON`);
  if (FROZEN.has(value)) return value as Json;
  if (stack.has(value)) throw new TypeError(`${path}: cyclic value`);
  stack.add(value);
  const proto = Object.getPrototypeOf(value);
  const out =
    Array.isArray(value) && proto === Array.prototype
      ? copyArray(value, path, stack)
      : copyObject(value, proto, path, stack);
  stack.delete(value);
  Object.freeze(out);
  FROZEN.add(out);
  return out;
}

function dataValue(source: object, key: string, path: string): unknown {
  const desc = Object.getOwnPropertyDescriptor(source, key);
  if (desc === undefined || !("value" in desc) || !desc.enumerable) {
    throw new TypeError(`${path}: hole, accessor or hidden property`);
  }
  return desc.value;
}

function copyArray(source: readonly unknown[], path: string, stack: Set<object>): Json[] {
  if (Reflect.ownKeys(source).length !== source.length + 1) {
    throw new TypeError(`${path}: sparse array or extra array properties`);
  }
  const out: Json[] = [];
  for (let i = 0; i < source.length; i++) {
    const at = `${path}[${i}]`;
    out.push(copy(dataValue(source, String(i), at), at, stack));
  }
  return out;
}

function copyObject(source: object, proto: unknown, path: string, stack: Set<object>): { [key: string]: Json } {
  if (proto !== Object.prototype && proto !== null) throw new TypeError(`${path}: not a plain object`);
  const out: { [key: string]: Json } = {};
  for (const key of Reflect.ownKeys(source)) {
    if (typeof key !== "string") throw new TypeError(`${path}: symbol key`);
    const at = `${path}.${key}`;
    const value = copy(dataValue(source, key, at), at, stack);
    Object.defineProperty(out, key, { value, enumerable: true, writable: true, configurable: true });
  }
  return out;
}

export function sameJson(a: Json, b: Json): boolean {
  if (a === b) return true;
  if (typeof a !== "object" || typeof b !== "object" || a === null || b === null) return false;
  if (Array.isArray(a)) {
    if (!Array.isArray(b) || a.length !== b.length) return false;
    for (let i = 0; i < a.length; i++) if (!sameJson(a[i] as Json, b[i] as Json)) return false;
    return true;
  }
  if (Array.isArray(b)) return false;
  const objA = a as { readonly [key: string]: Json };
  const objB = b as { readonly [key: string]: Json };
  const keys = Object.keys(objA);
  if (keys.length !== Object.keys(objB).length) return false;
  for (const key of keys) {
    if (!Object.hasOwn(objB, key) || !sameJson(objA[key] as Json, objB[key] as Json)) return false;
  }
  return true;
}

export function compareKeys(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0;
}
