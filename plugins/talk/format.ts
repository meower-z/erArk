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
    HInterruptCharaName: vars.sceneOtherName ?? vars.targetName,
    BookName: vars.bookName ?? "",
    FoodName: vars.foodName ?? "",
    MakeFoodTime: vars.makeFoodTime !== undefined ? String(vars.makeFoodTime) : "",
  };
  return normalized.replace(PLACEHOLDER_RE, (match, key: string, doctorSuffix: string | undefined) => {
    if (!Object.hasOwn(values, key)) return match;
    const value = values[key] ?? "";
    if (doctorSuffix && value.endsWith(doctorSuffix)) return value;
    return doctorSuffix ? `${value}${doctorSuffix}` : value;
  });
}

export function parseKojoPieces(text: string): readonly NarrativePiece[] {
  return text
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line.length > 0)
    .map((line) => ({ kind: "text", text: line }));
}
