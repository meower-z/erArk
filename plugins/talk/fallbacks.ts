import type { NarrativePiece } from "@erark/protocol";
import {
  APOLOGIZE_ACTION,
  CONFESSION_ACTION,
  EMBRACE_ACTION,
  GIVE_GIFT_ACTION,
  HAND_IN_HAND_ACTION,
  type InteractionOutcome,
  KISS_ACTION,
  LISTEN_COMPLAINT_ACTION,
  MASSAGE_ACTION,
  type RelationActionId,
  STROKE_ACTION,
} from "./shared.ts";

export interface FallbackStory {
  readonly notice: string;
  readonly story: readonly NarrativePiece[];
}

function lines(notice: string, text: string, speaker: string, speech: string): FallbackStory {
  return {
    notice,
    story: [
      { kind: "text", text },
      { kind: "speech", speaker, text: speech },
    ],
  };
}

export function fallbackStoryFor(
  action: RelationActionId,
  speaker: string,
  outcome: InteractionOutcome,
  giftItem: string | undefined,
): FallbackStory {
  switch (action) {
    case GIVE_GIFT_ACTION: {
      const item = giftItem ?? "一份精心准备的小礼物";
      return lines(
        `你将${item}递给了${speaker}。`,
        `${speaker}接过你递来的${item}，眉眼温和下来。`,
        speaker,
        "谢谢你的心意，博士，我很喜欢。",
      );
    }
    case LISTEN_COMPLAINT_ACTION:
      return lines(
        `你安静地听${speaker}倾诉了一会儿近来的烦心事。`,
        `${speaker}把积压的烦闷慢慢说完，紧绷的肩线渐渐松弛下来。`,
        speaker,
        "说出来轻松多了……谢谢你愿意听我讲这些，博士。",
      );
    case APOLOGIZE_ACTION:
      return outcome === "accept"
        ? lines(
            `你郑重向${speaker}道了歉。`,
            `${speaker}沉默了片刻，神色渐渐缓和下来。`,
            speaker,
            "我接受你的道歉。以后注意分寸。",
          )
        : lines(
            `你向${speaker}致歉，对方仍未完全消气。`,
            `${speaker}偏过视线，眉头依然没有舒展。`,
            speaker,
            "这件事没那么容易翻篇。让我再冷静一会儿。",
          );
    case STROKE_ACTION:
      if (outcome === "accept") {
        return lines(
          `你轻轻碰了碰${speaker}的手背与肩侧。`,
          `${speaker}没有躲开，神情比刚才柔和了些。`,
          speaker,
          "……别突然这么靠近。不过，这次就算了。",
        );
      }
      if (outcome === "leave") {
        return lines(
          `${speaker}拨开了你的手，转身离开了房间。`,
          `${speaker}明显不悦地退后一步，利落地收起手边物件转身离去。`,
          speaker,
          "现在不是做这种事的场合，请自重。",
        );
      }
      return lines(
        `${speaker}轻轻避开了你的触碰。`,
        `${speaker}不动声色地退开半步，保持着礼貌的距离。`,
        speaker,
        "这里不太合适，博士。",
      );
    case MASSAGE_ACTION:
      return outcome === "accept"
        ? lines(
            `你替${speaker}放松地按揉了紧绷的肩颈。`,
            `${speaker}闭上眼睛配合地放缓呼吸，积攒的疲惫渐渐散去。`,
            speaker,
            "力道刚刚好……肩颈确实松快了许多。",
          )
        : lines(
            `${speaker}婉拒了你的好意。`,
            `${speaker}略微侧身，示意现在不便。`,
            speaker,
            "现在旁边还有旁人，或者气氛不对，改天再说吧。",
          );
    case HAND_IN_HAND_ACTION:
      if (outcome === "accept") {
        return lines(
          `你握住了${speaker}的手。`,
          `${speaker}垂眸看了眼相扣的指节，轻轻回握住你。`,
          speaker,
          "你的手很暖。就这样待一会儿吧。",
        );
      }
      if (outcome === "leave") {
        return lines(
          `${speaker}抽回手，冷着脸离开了这里。`,
          `${speaker}立刻抽回了手，不再停留，快步离开了房间。`,
          speaker,
          "请看清场合，博士。",
        );
      }
      return lines(
        `${speaker}轻轻抽回了手。`,
        `${speaker}略作停顿，还是温和地把手收了回去。`,
        speaker,
        "眼下不太方便，等独处时再说吧。",
      );
    case EMBRACE_ACTION:
      if (outcome === "accept") {
        return lines(
          `你轻轻拥抱了${speaker}。`,
          `${speaker}在你怀中停顿了一瞬，随后缓缓放松了肩膀。`,
          speaker,
          "……嗯，就抱一会儿。",
        );
      }
      if (outcome === "leave") {
        return lines(
          `${speaker}推开了你，转身离开。`,
          `${speaker}迅速按住你的肩膀退开，脸色微沉地走出了房门。`,
          speaker,
          "在这种地方越界可不像你，我先走了。",
        );
      }
      return lines(
        `${speaker}婉拒了你的拥抱。`,
        `${speaker}轻抬起手示意止步，神情克制。`,
        speaker,
        "现在不太适合这样，冷静一点。",
      );
    case KISS_ACTION:
      if (outcome === "accept") {
        return lines(
          `你轻吻了${speaker}。`,
          `${speaker}微微阖上双目，安静地回应了这个轻柔而克制的吻。`,
          speaker,
          "……下不为例，不过，谢谢你的温柔。",
        );
      }
      if (outcome === "leave") {
        return lines(
          `${speaker}冷然避开，随即离开了房间。`,
          `${speaker}毫不犹豫地偏头躲开，眼神骤冷，径直走出了门外。`,
          speaker,
          "太过分了。在你想清楚边界之前，别来找我。",
        );
      }
      return lines(
        `${speaker}轻轻挡住了你的靠近。`,
        `${speaker}伸手轻抵住你的胸口，微微摇头。`,
        speaker,
        "还太早了些，博士。别这么着急。",
      );
    case CONFESSION_ACTION:
      return outcome === "accept"
        ? lines(
            `你向${speaker}郑重告白，彼此确立了恋人关系。`,
            `${speaker}静静听完你的话，长久凝视着你，最终轻轻颔首。`,
            speaker,
            "既然你把心意交给了我，那么从今往后，我也会以同等的诚意回应你。",
          )
        : lines(
            `你向${speaker}表露了心意，但对方希望再等等更合适的时机。`,
            `${speaker}认真听完你的话，神情温和却并未立刻答应。`,
            speaker,
            "这份心意我收到了。但现在并非最好的时机，等我们都准备得更充分再谈吧。",
          );
    default:
      throw new RangeError(`Unhandled relation action "${String(action)}"`);
  }
}
