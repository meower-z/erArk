export const TALK_ACTION = "talk.talk";
export function talkChoiceId(id: string) {
  return `${TALK_ACTION}.${id}`;
}
