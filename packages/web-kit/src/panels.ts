import { type Assembly, definePoint, type Point } from "@erark/base";
import type { Choice, StoryPacket, TurnPacket } from "@erark/protocol";

export interface ResultPanel {
  readonly owns: (choiceId: string) => boolean;
  readonly matches?: (packet: StoryPacket, choiceId: string) => boolean;
}

export const RESULT_PANELS: Point<ResultPanel> = definePoint<ResultPanel>("web.result_panels");

export function filterTopLevelChoices(assembly: Assembly, choices: readonly Choice[]): readonly Choice[] {
  const panels = assembly.entries(RESULT_PANELS);
  if (!panels.length) return choices;
  const filtered = choices.filter(({ id }) => !panels.some(([, panel]) => panel.owns(id)));
  return filtered.length === choices.length ? choices : filtered;
}

export function panelActionsFor(
  assembly: Assembly,
  packets: readonly StoryPacket[],
  choices: readonly Choice[],
): readonly Choice[] {
  return choices.filter(({ id }) =>
    packets.some((packet) => {
      const panel = assembly.get(RESULT_PANELS, packet.facts.action);
      return panel?.owns(id) && (!panel.matches || panel.matches(packet, id));
    }),
  );
}

export function hasResultPanel(assembly: Assembly, result: readonly (readonly TurnPacket[])[]): boolean {
  const latest = result.at(-1);
  return (
    latest?.some(
      (packet) => packet.kind === "story" && assembly.get(RESULT_PANELS, packet.facts.action) !== undefined,
    ) ?? false
  );
}
