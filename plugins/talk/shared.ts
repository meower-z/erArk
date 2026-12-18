export const TALK_LABEL = "聊天";
export const TALK_ACTION = "talk.talk";
export function talkChoiceId(id: string) {
  return `${TALK_ACTION}.${id}`;
}
