import type { NarrativePiece } from "@erark/protocol";

export interface KojoTemplateVars {
  readonly name: string;
  readonly targetName: string;
  readonly playerName: string;
  readonly sceneName: string;
  readonly sceneOtherName?: string;
  readonly bookName?: string;
  readonly foodName?: string;
  readonly makeFoodTime?: number;
}

const PLACEHOLDER_RE = /\{([A-Za-z]+)\}(博士)?/g;

export function interpolateKojo(template: string, vars: KojoTemplateVars): string {
  const normalized = template.replaceAll("\\n", "\n");
  const values: Record<string, string> = {
    Name: vars.name,
    NickName: vars.name,
    TargetName: vars.targetName,
    TargetNickName: vars.targetName,
    PlayerName: vars.playerName,
    PlayerNickName: vars.playerName,
    SceneName: vars.sceneName,
    SceneOneCharaName: vars.sceneOtherName ?? vars.targetName,
    BookName: vars.bookName ?? "",
    FoodName: vars.foodName ?? "",
    MakeFoodTime: vars.makeFoodTime !== undefined ? String(vars.makeFoodTime) : "",
  };
  return normalized.replace(PLACEHOLDER_RE, (match, key: string, doctorSuffix: string | undefined) => {
    if (!Object.hasOwn(values, key)) return match;
    const value = values[key] ?? "";
    if (doctorSuffix && value === "博士") return value;
    return doctorSuffix ? `${value}${doctorSuffix}` : value;
  });
}

function mergeMultilineQuotes(text: string): string[] {
  const rawLines = text
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line.length > 0);
  const paragraphs: string[] = [];
  let buffer = "";
  let depth = 0;
  for (const line of rawLines) {
    buffer = buffer.length > 0 ? `${buffer}\n${line}` : line;
    for (const ch of line) {
      if (ch === "“") depth += 1;
      else if (ch === "”" && depth > 0) depth -= 1;
    }
    if (depth === 0) {
      paragraphs.push(buffer);
      buffer = "";
    }
  }
  if (buffer.length > 0) paragraphs.push(buffer);
  return paragraphs;
}

const PLAYER_CUE_RE = /(?:^|[，,。！!？?])你[^，,。？！]{0,14}$/;
const PRONOUN_CUE_RE = /(?:^|[，,。！!？?])(?:她|他)/;
const SPEECH_PREFIX_RE = /[：:]\s*$/;
const SPEECH_VERB_RE =
  /(?:说|问|答|道|喊|喃|笑|叹|嘀咕|反问|补充|提醒|回应|回答|说道|询问|抱怨|抗议|冷淡|讥讽|别处|摇摇头|眼神|目光|表情|口吻|声音|脚|惊奇|置信)\s*[：:，,]\s*$/;
const SPEECH_END_PUNCT_RE = /[。？！…~—!?.]$/;
const PLAYER_TRAILING_RE = /^你[^，,。？！]{0,10}(?:说|问|答|回答|说道|嘀咕|小声说|笑道)/;
const PRONOUN_TRAILING_RE = /^(?:她|他)/;
const TRIVIAL_PREFIX_RE = /^(?:你|她|他)(?:笑着|小声|轻声|急忙|坏笑)?(?:说|问|答|回答|说道|笑道|嘀咕道?)[：:]?$/;
const TRIVIAL_TRAILING_RE = /^(?:她|他|你)(?:说|问|答|回答|说道|反问|嘀咕道|小声说|愉快的说)[。.]?$/;

function hasNpcTrailing(after: string, defaultSpeaker: string): boolean {
  return PRONOUN_TRAILING_RE.test(after) || (defaultSpeaker.length > 0 && after.startsWith(defaultSpeaker));
}

function hasNpcCue(cleanBefore: string, defaultSpeaker: string): boolean {
  return PRONOUN_CUE_RE.test(cleanBefore) || (defaultSpeaker.length > 0 && cleanBefore.includes(defaultSpeaker));
}

function isScareQuote(before: string, quoted: string, after: string, defaultSpeaker: string): boolean {
  if (quoted.length === 0) return true;
  if (after.startsWith("这个词") || after.startsWith("的词") || after.startsWith("孩子")) return true;
  if (before.endsWith("的") && !SPEECH_PREFIX_RE.test(before) && !SPEECH_VERB_RE.test(before)) return true;
  if (before.length > 0 && !SPEECH_PREFIX_RE.test(before) && !SPEECH_VERB_RE.test(before)) {
    if (!SPEECH_END_PUNCT_RE.test(quoted) && quoted.length <= 8) return true;
    if (after.length > 0 && !PLAYER_TRAILING_RE.test(after) && !hasNpcTrailing(after, defaultSpeaker)) {
      if (!/[，,。？！…]$/.test(before)) return true;
    }
  }
  return false;
}

function inferSpeaker(
  before: string,
  quoted: string,
  after: string,
  defaultSpeaker: string,
  playerName: string,
  lastSpeaker: string | undefined,
  prevEndedQuestion: boolean,
): string {
  const cleanBefore = before.replace(/[：:，,\s]+$/, "");
  if (
    ((SPEECH_PREFIX_RE.test(before) || SPEECH_VERB_RE.test(before)) && PLAYER_CUE_RE.test(cleanBefore)) ||
    PLAYER_TRAILING_RE.test(after)
  ) {
    return playerName;
  }
  if (hasNpcTrailing(after, defaultSpeaker)) return defaultSpeaker;
  if (cleanBefore.length > 0 && hasNpcCue(cleanBefore, defaultSpeaker)) return defaultSpeaker;
  if (quoted.includes(defaultSpeaker) && !quoted.includes(playerName) && !quoted.includes("博士")) {
    return playerName;
  }
  if (quoted.includes("博士") || (playerName.length > 0 && quoted.includes(playerName))) {
    return defaultSpeaker;
  }
  if (before.length === 0 && after.length === 0 && lastSpeaker === defaultSpeaker && prevEndedQuestion) {
    return playerName;
  }
  return defaultSpeaker;
}

function cleanNarrationFragment(fragment: string): string {
  return fragment.replace(/^[，,：:\s]+/, "").replace(/[：:\s]+$/, "");
}

export function parseKojoPieces(text: string, defaultSpeaker: string, playerName: string): readonly NarrativePiece[] {
  const paragraphs = mergeMultilineQuotes(text);
  const pieces: NarrativePiece[] = [];
  let lastSpeaker: string | undefined;
  let prevEndedQuestion = false;

  for (const paragraph of paragraphs) {
    const quotes: { readonly start: number; readonly end: number; readonly content: string }[] = [];
    const quoteRe = /“([^”]*)”/g;
    for (const match of paragraph.matchAll(quoteRe)) {
      if (match.index === undefined) continue;
      const content = match[1] ?? "";
      const before = paragraph.slice(0, match.index).trim();
      const after = paragraph.slice(match.index + match[0].length).trim();
      if (!isScareQuote(before, content, after, defaultSpeaker)) {
        quotes.push({ start: match.index, end: match.index + match[0].length, content });
      }
    }

    if (quotes.length === 0 || defaultSpeaker.length === 0) {
      pieces.push({ kind: "text", text: paragraph });
      prevEndedQuestion = false;
      continue;
    }

    let cursor = 0;
    let paragraphSpeaker: string | undefined;
    for (let i = 0; i < quotes.length; i += 1) {
      const q = quotes[i];
      if (!q) continue;
      const rawBefore = paragraph.slice(cursor, q.start).trim();
      const nextStart = quotes[i + 1]?.start ?? paragraph.length;
      const rawAfter = paragraph.slice(q.end, nextStart).trim();

      const speaker =
        paragraphSpeaker !== undefined && rawBefore.length === 0
          ? paragraphSpeaker
          : inferSpeaker(rawBefore, q.content, rawAfter, defaultSpeaker, playerName, lastSpeaker, prevEndedQuestion);
      paragraphSpeaker = speaker;
      lastSpeaker = speaker;
      prevEndedQuestion = q.content.trim().endsWith("？") || q.content.trim().endsWith("?");

      if (rawBefore.length > 0 && !TRIVIAL_PREFIX_RE.test(rawBefore)) {
        const cleaned = cleanNarrationFragment(rawBefore);
        if (cleaned.length > 0) pieces.push({ kind: "text", text: cleaned });
      }
      pieces.push({ kind: "speech", speaker, text: q.content.trim() });
      cursor = q.end;
    }

    const tail = paragraph.slice(cursor).trim();
    if (tail.length > 0 && !TRIVIAL_TRAILING_RE.test(tail)) {
      const cleaned = cleanNarrationFragment(tail);
      if (cleaned.length > 0) pieces.push({ kind: "text", text: cleaned });
    }
  }

  return pieces;
}
