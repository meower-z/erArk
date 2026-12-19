import { type Assembly, contribute } from "@erark/base";
import { globalField, globalMap, type Json, type TriggerView, type WriteHandle } from "@erark/kernel";
import { type companionOf, locationOf, nameOf, npcsInRoom, stayedWithPlayer } from "@erark/plugin-world";
import { companionChoiceId } from "@erark/plugin-world/shared";
import { COMMANDS, FIELDS, INSTRUCTIONS, MAPS, NARRATE } from "@erark/session";
import {
  BORROW_PANEL_COMMAND,
  borrowChoiceId,
  READ_PANEL_COMMAND,
  readPickChoiceId,
  returnChoiceId,
} from "./shared.ts";

type Chapter = readonly [title: string, text: string];
export interface Book {
  readonly kind: "read";
  readonly id: string;
  readonly title: string;
  readonly summary?: string;
  readonly chapters: readonly [Chapter, ...Chapter[]];
}

export interface Library {
  readonly kind: "library";
  readonly books: readonly [Book, ...Book[]];
}

export type LibraryFacility = "seat";
type RoomEntry = { readonly kind: string } | string;
type RoomFacilities = ReadonlyMap<string, RoomEntry>;

export const MAX_BORROWED_BOOKS = 3;
const BORROW_COMMAND = "stamina.borrow";
const RETURN_COMMAND = "stamina.return";
const READ_ACTION = "stamina.read";

const READ = globalMap<number>("stamina.chapters_read");
const BORROWED = globalField<readonly string[]>("stamina.borrowed_books", []);
const LAST_READ_BOOK = globalField<string>("stamina.last_read_book", "");

const BOOKS = new WeakMap<Assembly, ReadonlyMap<string, Book>>();

function isBook(entry: RoomEntry | undefined): entry is Book {
  return typeof entry === "object" && entry !== null && entry.kind === "read";
}

function isLibrary(entry: RoomEntry | undefined): entry is Library {
  return typeof entry === "object" && entry !== null && entry.kind === "library";
}

function resolveBooks(assembly: Assembly, rooms: ReadonlyMap<string, RoomFacilities>): ReadonlyMap<string, Book> {
  const cached = BOOKS.get(assembly);
  if (cached !== undefined) return cached;
  const catalog = new Map<string, Book>();
  const register = (book: Book) => {
    const existing = catalog.get(book.id);
    if (existing !== undefined && existing !== book) throw new Error(`Duplicate book "${book.id}"`);
    catalog.set(book.id, book);
  };
  for (const activities of rooms.values()) {
    const single = activities.get("read");
    if (isBook(single)) register(single);
    const shelf = activities.get("library");
    if (isLibrary(shelf)) {
      for (const book of shelf.books) register(book);
    }
  }
  BOOKS.set(assembly, catalog);
  return catalog;
}

function stringParam(params: Json | undefined, key: string): string | undefined {
  if (!params || typeof params !== "object" || Array.isArray(params)) return undefined;
  const value = (params as { readonly [name: string]: Json })[key];
  return typeof value === "string" && value.length > 0 ? value : undefined;
}

function progressSummary(r: TriggerView, book: Book): string {
  const count = r.getGlobalMap(READ, book.id) ?? 0;
  const total = book.chapters.length;
  if (count === 0) return `未读（共${total}章）`;
  if (count < total) return `阅读进度 ${count}/${total}`;
  if (count === total) return `已读完（${total}/${total}）`;
  const current = ((count - 1) % total) + 1;
  return current === total ? `已读完（${total}/${total}）` : `重读进度 ${current}/${total}`;
}

export function readChapter(w: WriteHandle, book: Book): void {
  w.putGlobalMap(READ, book.id, (w.getGlobalMap(READ, book.id) ?? 0) + 1);
  w.setGlobal(LAST_READ_BOOK, book.id);
}

export function readingProgress(r: TriggerView, book: Book) {
  const count = r.getGlobalMap(READ, book.id) ?? 0;
  if (!count) return undefined;
  const index = (count - 1) % book.chapters.length;
  const chapter = book.chapters[index];
  if (!chapter) throw new RangeError(`Missing chapter for ${book.id}`);
  return { index, chapter, rereading: count > book.chapters.length };
}

export function readingResult(r: TriggerView, book: Book, companion: ReturnType<typeof companionOf>) {
  const read = readingProgress(r, book);
  if (!read) throw new RangeError(`No chapter read for ${book.id}`);
  const [title, body] = read.chapter;
  const current = read.index + 1;
  const total = book.chapters.length;
  const heading = `${read.rereading ? "重读" : ""}${book.title}· 第${current}章 ${title}`;
  const progress = current === total ? `已读完（${current}/${total}）` : `阅读进度 ${current}/${total}`;
  const note =
    companion && !companion.present ? `${companion.name}中途按日程先离开了，你独自把这一章读完。` : undefined;
  return {
    notice: [{ kind: "text", text: heading }],
    story: [body, ...(note ? [note] : []), progress].map((text) => ({ kind: "text" as const, text })),
  } as const;
}

export function createLibraryRuntime(
  allRooms: (assembly: Assembly) => ReadonlyMap<string, RoomFacilities>,
  facilitiesHere: (r: TriggerView, assembly: Assembly) => RoomFacilities | undefined,
) {
  function catalog(assembly: Assembly): ReadonlyMap<string, Book> {
    return resolveBooks(assembly, allRooms(assembly));
  }

  function libraryHere(r: TriggerView, assembly: Assembly): Library | undefined {
    const entry = facilitiesHere(r, assembly)?.get("library");
    return isLibrary(entry) ? entry : undefined;
  }

  function defaultBookHere(r: TriggerView, assembly: Assembly): Book | undefined {
    const here = facilitiesHere(r, assembly);
    if (!here) return undefined;
    const single = here.get("read");
    if (isBook(single)) return single;
    const shelf = here.get("library");
    return isLibrary(shelf) ? shelf.books[0] : undefined;
  }

  function borrowedBooks(r: TriggerView, assembly: Assembly): Book[] {
    const books = catalog(assembly);
    const result: Book[] = [];
    for (const id of r.getGlobal(BORROWED)) {
      const book = books.get(id);
      if (book) result.push(book);
    }
    return result;
  }

  function readableBooks(r: TriggerView, assembly: Assembly): Book[] {
    const here = facilitiesHere(r, assembly);
    if (!here || !(here.has("seat") || here.has("read") || here.has("library"))) return [];
    const borrowed = borrowedBooks(r, assembly);
    const localDefault = defaultBookHere(r, assembly);
    if (localDefault && !borrowed.some((book) => book.id === localDefault.id)) {
      return [...borrowed, localDefault];
    }
    return borrowed;
  }

  function resolveReadingBook(r: TriggerView, assembly: Assembly, args: Json | undefined): Book | undefined {
    const readable = readableBooks(r, assembly);
    if (readable.length === 0) return undefined;
    const bookId = stringParam(args, "bookId");
    if (bookId !== undefined) return readable.find((book) => book.id === bookId);
    return readable.length === 1 ? readable[0] : undefined;
  }

  function narratedBook(r: TriggerView, assembly: Assembly, args: Json | undefined): Book | undefined {
    const books = catalog(assembly);
    const bookId = stringParam(args, "bookId") ?? (r.getGlobal(LAST_READ_BOOK) || undefined);
    if (bookId !== undefined) return books.get(bookId);
    return defaultBookHere(r, assembly);
  }

  function lastReadChapterFor(r: TriggerView, assembly: Assembly, bookId: string): number | undefined {
    const lastId = r.getGlobal(LAST_READ_BOOK) || defaultBookHere(r, assembly)?.id;
    if (lastId !== bookId) return undefined;
    const book = catalog(assembly).get(bookId);
    return book ? readingProgress(r, book)?.index : undefined;
  }

  function libraryNotice(
    r: TriggerView,
    assembly: Assembly,
    library: Library,
    headline?: string,
  ): { kind: "text"; text: string }[] {
    const borrowed = borrowedBooks(r, assembly);
    const borrowedIds = new Set(borrowed.map((book) => book.id));
    const count = borrowed.length;
    const capNote = count >= MAX_BORROWED_BOOKS ? "，已达借阅上限，归还后可继续借阅" : "";
    const header = headline ?? `图书馆藏书（已借 ${count}/${MAX_BORROWED_BOOKS} 本${capNote}）：`;
    const lines = library.books.map((book) => {
      const tag = borrowedIds.has(book.id) ? "［已借］" : "";
      const summary = book.summary ? `：${book.summary}` : "";
      return `${book.title}${tag} — ${progressSummary(r, book)}${summary}`;
    });
    return [header, ...lines].map((text) => ({ kind: "text" as const, text }));
  }

  const contributions = [
    contribute(MAPS, READ.id, READ),
    contribute(FIELDS, BORROWED.id, BORROWED),
    contribute(FIELDS, LAST_READ_BOOK.id, LAST_READ_BOOK),
    contribute(INSTRUCTIONS, BORROW_PANEL_COMMAND, (r, assembly) => {
      const library = libraryHere(r, assembly);
      if (!library) return [];
      const borrowed = borrowedBooks(r, assembly);
      const borrowedIds = new Set(borrowed.map((book) => book.id));
      return [
        { id: BORROW_PANEL_COMMAND, label: "借阅书籍", kind: "command" as const, command: BORROW_PANEL_COMMAND },
        ...library.books.flatMap((book) => {
          if (borrowedIds.has(book.id)) {
            return [
              {
                id: returnChoiceId(book.id),
                label: `归还${book.title}`,
                kind: "command" as const,
                command: RETURN_COMMAND,
                params: { bookId: book.id },
              },
            ];
          }
          if (borrowed.length >= MAX_BORROWED_BOOKS) return [];
          return [
            {
              id: borrowChoiceId(book.id),
              label: `借阅${book.title}`,
              kind: "command" as const,
              command: BORROW_COMMAND,
              params: { bookId: book.id },
            },
          ];
        }),
      ];
    }),
    contribute(INSTRUCTIONS, READ_ACTION, (r, assembly) => {
      const readable = readableBooks(r, assembly);
      if (readable.length === 0) return [];
      const companions = npcsInRoom(r, locationOf(r, r.playerId)).filter((who) => stayedWithPlayer(r, who, r.clock));
      if (readable.length === 1) {
        const book = readable[0];
        if (!book) return [];
        return [
          { id: READ_ACTION, label: "读书", action: READ_ACTION, args: { bookId: book.id } },
          ...companions.map((companion) => ({
            id: companionChoiceId(READ_ACTION, companion),
            label: "读书",
            action: READ_ACTION,
            args: { bookId: book.id, companion },
          })),
        ];
      }
      return [
        { id: READ_PANEL_COMMAND, label: "读书", kind: "command" as const, command: READ_PANEL_COMMAND },
        ...companions.map((target) => ({
          id: companionChoiceId(READ_PANEL_COMMAND, target),
          label: "读书",
          kind: "command" as const,
          command: READ_PANEL_COMMAND,
          params: { target },
        })),
        ...readable.flatMap((book) => [
          { id: readPickChoiceId(book.id), label: book.title, action: READ_ACTION, args: { bookId: book.id } },
          ...companions.map((companion) => ({
            id: readPickChoiceId(book.id, companion),
            label: book.title,
            action: READ_ACTION,
            args: { bookId: book.id, companion },
          })),
        ]),
      ];
    }),
    contribute(COMMANDS, BORROW_PANEL_COMMAND, { run: () => {} }),
    contribute(COMMANDS, BORROW_COMMAND, {
      run(w, params, assembly) {
        const library = libraryHere(w, assembly);
        const bookId = stringParam(params, "bookId");
        const current = borrowedBooks(w, assembly).map((book) => book.id);
        if (
          !library ||
          bookId === undefined ||
          !library.books.some((book) => book.id === bookId) ||
          current.includes(bookId) ||
          current.length >= MAX_BORROWED_BOOKS
        ) {
          throw new RangeError(`Cannot borrow "${bookId ?? ""}"`);
        }
        w.setGlobal(BORROWED, [...current, bookId]);
      },
    }),
    contribute(COMMANDS, RETURN_COMMAND, {
      run(w, params, assembly) {
        const library = libraryHere(w, assembly);
        const bookId = stringParam(params, "bookId");
        const current = w.getGlobal(BORROWED);
        if (!library || bookId === undefined || !current.includes(bookId)) {
          throw new RangeError(`Cannot return "${bookId ?? ""}"`);
        }
        w.setGlobal(
          BORROWED,
          current.filter((id) => id !== bookId),
        );
      },
    }),
    contribute(COMMANDS, READ_PANEL_COMMAND, { run: () => {} }),
    contribute(NARRATE, BORROW_PANEL_COMMAND, (r, { instruction }, assembly) => {
      if (instruction.kind !== "command") return null;
      const library = libraryHere(r, assembly);
      if (instruction.command === BORROW_PANEL_COMMAND && library) {
        return {
          kind: "story",
          facts: { now: r.clock, actor: r.playerId, action: BORROW_PANEL_COMMAND },
          notice: libraryNotice(r, assembly, library),
        };
      }
      if (instruction.command === BORROW_COMMAND && library) {
        const bookId = stringParam(instruction.params, "bookId");
        const book = bookId ? catalog(assembly).get(bookId) : undefined;
        if (!book) return null;
        const count = borrowedBooks(r, assembly).length;
        const capNote = count >= MAX_BORROWED_BOOKS ? "，已达借阅上限" : "";
        return {
          kind: "story",
          facts: { now: r.clock, actor: r.playerId, action: BORROW_PANEL_COMMAND },
          notice: libraryNotice(
            r,
            assembly,
            library,
            `已借阅${book.title}。（当前已借 ${count}/${MAX_BORROWED_BOOKS} 本${capNote}）`,
          ),
        };
      }
      if (instruction.command === RETURN_COMMAND && library) {
        const bookId = stringParam(instruction.params, "bookId");
        const book = bookId ? catalog(assembly).get(bookId) : undefined;
        if (!book) return null;
        const count = borrowedBooks(r, assembly).length;
        return {
          kind: "story",
          facts: { now: r.clock, actor: r.playerId, action: BORROW_PANEL_COMMAND },
          notice: libraryNotice(
            r,
            assembly,
            library,
            `已归还${book.title}。（当前已借 ${count}/${MAX_BORROWED_BOOKS} 本）`,
          ),
        };
      }
      if (instruction.command === READ_PANEL_COMMAND) {
        const readable = readableBooks(r, assembly);
        if (readable.length === 0) return null;
        const target = stringParam(instruction.params, "target");
        const borrowedIds = new Set(r.getGlobal(BORROWED));
        const header = target ? `选择要和${nameOf(r, target)}一起读的书：` : "选择要读的书：";
        const lines = readable.map((book) => {
          const note = borrowedIds.has(book.id) ? "" : "（馆内阅览）";
          return `${book.title}${note} — ${progressSummary(r, book)}`;
        });
        return {
          kind: "story",
          facts: { now: r.clock, actor: r.playerId, action: READ_PANEL_COMMAND, ...(target && { target }) },
          notice: [header, ...lines].map((text) => ({ kind: "text" as const, text })),
        };
      }
      return null;
    }),
  ];

  return {
    contributions,
    resolveReadingBook,
    narratedBook,
    lastReadChapterFor,
  };
}
