import { type Dirent, existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { basename, dirname, join, resolve } from "node:path";
import type { FileSystem } from "typescript/unstable/fs";

export interface OverlayFs {
  readonly fs: FileSystem | undefined;
  hasFile(absPath: string): boolean;
  readText(absPath: string): string | null;
  listSubdirs(absDir: string): readonly string[];
}

function isRealFile(absPath: string): boolean {
  return statSync(absPath, { throwIfNoEntry: false })?.isFile() === true;
}

function isDirEntry(absDir: string, entry: Dirent): boolean {
  if (entry.isDirectory()) return true;
  if (!entry.isSymbolicLink()) return false;
  return statSync(join(absDir, entry.name), { throwIfNoEntry: false })?.isDirectory() === true;
}

export function createOverlayFs(root: string, overrides?: Readonly<Record<string, string | null>>): OverlayFs {
  if (overrides === undefined) {
    return {
      fs: undefined,
      hasFile: (absPath) => isRealFile(absPath),
      readText: (absPath) => (isRealFile(absPath) ? readFileSync(absPath, "utf8") : null),
      listSubdirs: (absDir) =>
        existsSync(absDir)
          ? readdirSync(absDir, { withFileTypes: true })
              .filter((d) => isDirEntry(absDir, d))
              .map((d) => d.name)
              .sort()
          : [],
    };
  }

  const normalized: Record<string, string | null> = {};
  const virtualDirs = new Set<string>();
  const touchedDirs = new Set<string>();

  for (const [k, v] of Object.entries(overrides)) {
    const abs = resolve(root, k);
    normalized[abs] = v;
    touchedDirs.add(dirname(abs));
    if (v !== null) {
      let cur = dirname(abs);
      while (cur.startsWith(root) && cur.length >= root.length) {
        virtualDirs.add(cur);
        touchedDirs.add(dirname(cur));
        const parent = dirname(cur);
        if (parent === cur) break;
        cur = parent;
      }
    }
  }

  const hasFile = (absPath: string): boolean => {
    const abs = resolve(absPath);
    return Object.hasOwn(normalized, abs) ? normalized[abs] !== null : isRealFile(abs);
  };

  const readText = (absPath: string): string | null => {
    const abs = resolve(absPath);
    if (Object.hasOwn(normalized, abs)) return normalized[abs] ?? null;
    return isRealFile(abs) ? readFileSync(abs, "utf8") : null;
  };

  const listEntries = (absDir: string) => {
    const files = new Set<string>();
    const directories = new Set<string>();
    if (existsSync(absDir)) {
      for (const entry of readdirSync(absDir, { withFileTypes: true })) {
        if (isDirEntry(absDir, entry)) directories.add(entry.name);
        else files.add(entry.name);
      }
    }
    for (const [filePath, content] of Object.entries(normalized)) {
      if (dirname(filePath) !== absDir) continue;
      const base = basename(filePath);
      if (content === null) files.delete(base);
      else files.add(base);
    }
    for (const vd of virtualDirs) {
      if (vd !== absDir && dirname(vd) === absDir) {
        const base = basename(vd);
        files.delete(base);
        directories.add(base);
      }
    }
    return {
      files: [...files].sort(),
      directories: [...directories].sort(),
    };
  };

  const fs: FileSystem = {
    readFile(fileName) {
      const abs = resolve(fileName);
      return Object.hasOwn(normalized, abs) ? normalized[abs] : undefined;
    },
    fileExists(fileName) {
      const abs = resolve(fileName);
      return Object.hasOwn(normalized, abs) ? normalized[abs] !== null : undefined;
    },
    directoryExists(directoryName) {
      const abs = resolve(directoryName);
      return virtualDirs.has(abs) ? true : undefined;
    },
    getAccessibleEntries(directoryName) {
      const abs = resolve(directoryName);
      return touchedDirs.has(abs) || virtualDirs.has(abs) ? listEntries(abs) : undefined;
    },
  };

  return {
    fs,
    hasFile,
    readText,
    listSubdirs: (absDir) => listEntries(resolve(absDir)).directories,
  };
}
