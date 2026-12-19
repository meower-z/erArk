import { defineView, type ViewKey } from "@erark/protocol";

export const FOLLOW_ACTION = "schedule.follow";
export const END_FOLLOW_ACTION = "schedule.end_follow";
export const FOLLOW_LABEL = "邀请同行";
export const END_FOLLOW_LABEL = "结束同行";
export const FOLLOWING_STATUS = "同行中";

export function followChoiceId(actor: string) {
  return `${FOLLOW_ACTION}.${actor}`;
}

export function endFollowChoiceId(actor: string) {
  return `${END_FOLLOW_ACTION}.${actor}`;
}

export type NpcActivityView = Readonly<Record<string, string>>;
export const NPC_ACTIVITY_VIEW: ViewKey<NpcActivityView> = defineView<NpcActivityView>("schedule.activity");

export type FollowView = {
  readonly follower: string | null;
  readonly activities: Readonly<Record<string, string>>;
};
export const FOLLOW_VIEW: ViewKey<FollowView> = defineView<FollowView>("schedule.follow");
