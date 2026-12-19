import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import type { Page } from "playwright-core";
import type { Frame } from "../packages/protocol/src/index.ts";
import { waitMinutes } from "./daily-actions.ts";
import { choose, dismissResultDialog, openGame, travel } from "./daily-game.ts";

test("Amiya responds to daily life and remembers conversations and story events after loading", async (t) => {
  const saveDir = await mkdtemp(join(tmpdir(), "erark-story-"));
  t.after(() => rm(saveDir, { recursive: true, force: true }));
  const page = await openGame(t, { saveDir });
  const round = page.locator(".er-round").last();
  const talk = async () => {
    await choose(page, "聊天");
    return round.locator('.er-packet[data-packet="story"]').first().innerText();
  };
  await choose(page, "前往走廊");
  await choose(page, "前往食堂");
  const first = await talk();
  assert.match(first, /阿米娅|作为罗德岛的领导者/);
  const second = await talk();
  assert.match(second, /阿米娅|作为罗德岛的领导者/);
  assert.notEqual(second, first);
  assert.equal(await page.getByText("【干员事件】阿米娅的咖啡").count(), 0);
  await choose(page, "聊天");
  assert.match(await round.innerText(), /【干员事件】阿米娅的咖啡/);
  assert.match(await round.innerText(), /我学会了您习惯的口味/);

  const dialog = page.getByRole("dialog");
  await dismissResultDialog(page);
  await page.getByRole("button", { name: "行动记录" }).click();
  assert.match(await round.innerText(), /阿米娅.*阿米娅的咖啡/s);
  await page.keyboard.press("Escape");
  const slot = dialog.getByRole("listitem").filter({ hasText: "存档 1" });
  await page.getByRole("button", { name: "存档", exact: true }).click();
  await slot.getByRole("button", { name: "保存" }).click();
  await dialog.getByText("已保存至存档 1。").waitFor();
  await page.keyboard.press("Escape");
  const next = await talk();
  assert.match(next, /阿米娅|作为罗德岛的领导者/);
  assert.notEqual(next, first);
  assert.notEqual(next, second);
  await page.getByRole("button", { name: "读档", exact: true }).click();
  await slot.getByRole("button", { name: "读取" }).click();
  await dialog.waitFor({ state: "hidden" });
  assert.equal(await talk(), next);
  assert.doesNotMatch(await round.innerText(), /【干员事件】/);

  await choose(page, "品尝美食");
  assert.match(await round.innerText(), /“.*早餐/);
  await choose(page, "前往走廊");
  await choose(page, "前往博士办公室");
  await page.getByRole("button", { name: "凯尔希", pressed: true }).click();
  await choose(page, "处理公务");
  assert.match(await round.innerText(), /阿米娅来到了博士办公室/);
  assert.doesNotMatch(await round.innerText(), /博士，今天信使们|博士，辛苦了|稍微休息一下/);
  await choose(page, "处理公务");
  assert.match(await round.innerText(), /博士，今天信使们|博士，辛苦了|稍微休息一下/);
  await page.getByRole("button", { name: "行动记录" }).click();
  assert.match(await round.innerText(), /阿米娅/);
  await page.keyboard.press("Escape");
  await choose(page, "休息");
  assert.match(await round.innerText(), /博士.*阿米娅放轻了翻动文件的声音/s);
  await choose(page, "处理公务", 2);
  await waitMinutes(page, 240);
  await choose(page, "前往走廊");
  await choose(page, "前往博士房间");
  await choose(page, "睡觉");
  assert.match(await round.innerText(), /【日常事件】新的一天/);
  assert.match(await round.innerText(), /早安，博士！昨晚睡得好吗？/);
  await dismissResultDialog(page);
  await choose(page, "前往走廊");
  assert.doesNotMatch(await round.innerText(), /【日常事件】/);
});

test("Kal'tsit comments on each chapter when reading together", async (t) => {
  const page = await openGame(t);
  await choose(page, "前往走廊");
  await choose(page, "前往博士办公室");
  await choose(page, "邀请同行");
  await travel(page, "图书馆", "图书馆");
  for (const reply of [/保留纸质文献/, /久坐后/, /铁壁与荒原/, /医疗部和控制中枢/, /忙完一天/, /把书放回原位/]) {
    await choose(page, "读书");
    assert.match(await page.getByRole("dialog").innerText(), reply);
    await dismissResultDialog(page);
  }
});

for (const stage of ["colleague", "close"]) {
  test(`Kal'tsit uses original lunch dialogue only when its relationship condition matches (${stage})`, async (t) => {
    const page = await openGame(t);
    if (stage === "close") {
      await choose(page, "前往博士办公室");
      await choose(page, "聊天", 3);
      await dismissResultDialog(page);
      await waitMinutes(page, 270);
    } else {
      await waitMinutes(page, 300);
    }
    await choose(page, "前往食堂");
    const kaltsit = page.getByRole("button", { name: "凯尔希", exact: true });
    if ((await kaltsit.getAttribute("aria-pressed")) !== "true") await kaltsit.click();
    await choose(page, "品尝美食");
    const lunch = await page.locator(".er-round").last().innerText();
    const original = /漫长的岁月成就凯尔希/;
    const fallback = /午休时间就只用来进食与放松/;
    assert.match(lunch, stage === "close" ? original : fallback);
    assert.doesNotMatch(lunch, stage === "close" ? fallback : original);
  });
}

for (const companion of [
  { name: "阿米娅", room: "食堂", region: "生活娱乐区", returnRegion: "控制中枢" },
  { name: "凯尔希", room: "博士办公室", region: undefined, returnRegion: undefined },
]) {
  test(`making coffee in the lounge with ${companion.name} keeps Doctor as initiator without inverted titles`, async (t) => {
    const page = await openGame(t);
    await travel(page, companion.room, companion.region);
    await choose(page, "邀请同行");
    const inviteText = await page.locator(".er-round").last().innerText();
    assert.doesNotMatch(
      inviteText,
      new RegExp(`${companion.name}(对这附近的区域很好奇|称自己迷路了|说需要博士的帮助)`),
    );
    await travel(page, "茶水间", companion.returnRegion);
    await waitMinutes(page, 5);
    await choose(page, "泡咖啡");
    const coffeeText = await page.locator(".er-round").last().innerText();
    assert.doesNotMatch(coffeeText, new RegExp(`${companion.name}博士|博士博士|她能感受到清晨的凉意`));
    assert.match(coffeeText, /咖啡/);
  });
}

test("nighttime sleep at 22:00 never selects daytime sleep kojo across repeated nights", async (t) => {
  const page = await openGame(t);
  for (let night = 0; night < 6; night++) {
    await choose(page, "等待一个小时", 15);
    await choose(page, "睡觉");
    const sleepText = await page.locator(".er-round").last().innerText();
    assert.doesNotMatch(sleepText, /阳光|白天|明亮的房间/);
    if (await page.getByRole("dialog", { name: "行动结果" }).isVisible()) {
      await dismissResultDialog(page);
    } else if (await page.getByRole("log").isVisible()) {
      await page.getByRole("log").click();
    }
  }
});

test("consecutive reading turns with Amiya vary across turns without repeating back-to-back", async (t) => {
  const page = await openGame(t);
  await travel(page, "食堂", "生活娱乐区");
  await choose(page, "邀请同行");
  await travel(page, "图书馆", "图书馆");
  const replies: string[] = [];
  for (let i = 0; i < 6; i++) {
    await choose(page, "读书");
    const stories = await page.locator('.er-round:last-child .er-packet[data-packet="story"]').allInnerTexts();
    const reply = stories[stories.length - 1] ?? "";
    assert.ok(reply.length > 0);
    if (replies.length > 0) assert.notEqual(reply, replies[replies.length - 1]);
    replies.push(reply);
    await dismissResultDialog(page);
  }
  assert.ok(new Set(replies).size >= 2);
});

test("solo exercise hunger warning stays visible alongside solo kojo", async (t) => {
  const page = await openGame(t);
  await travel(page, "健身区", "训练场");
  await choose(page, "锻炼身体");
  const log = page.getByRole("log");
  const exerciseStory = await log.locator(".er-story-body").innerText();
  const exerciseNotices = await log.locator(".er-notice").allTextContents();
  assert.ok(exerciseStory.trim().length > 0);
  assert.ok(exerciseNotices.includes("肚子有些饿了，该去吃点东西。"));
  assert.equal(
    exerciseNotices.some((text) => text.includes("你在健身区做完一组训练")),
    false,
  );
});

test("solo work exhaustion warning stays visible alongside solo kojo", async (t) => {
  const page = await openGame(t);
  await choose(page, "前往走廊");
  await choose(page, "前往博士办公室");
  await waitMinutes(page, 480);
  const selected = page.locator('.er-person[aria-pressed="true"]');
  if (await selected.count()) await selected.click();
  await choose(page, "处理公务");
  assert.equal(await page.getByRole("meter", { name: "博士体力" }).getAttribute("value"), "0");
  const log = page.getByRole("log");
  const workStory = await log.locator(".er-story-body").innerText();
  const workNotices = await log.locator(".er-notice").allTextContents();
  assert.ok(workStory.trim().length > 0);
  assert.ok(workNotices.includes("你已经精疲力竭，最好尽早回宿舍休息。"));
  assert.equal(
    workNotices.some((text) => text.includes("你在桌前理清了一批文件")),
    false,
  );
});

test("everyday chats with Amiya across canteen and office mix character and general kojo", async (t) => {
  const page = await openGame(t);
  const chat = async () => {
    await choose(page, "聊天");
    if (await page.getByRole("dialog", { name: "行动结果" }).isVisible()) await dismissResultDialog(page);
  };

  await travel(page, "食堂", "生活娱乐区");
  for (let i = 0; i < 4; i++) await chat();
  await choose(page, "邀请同行");
  await travel(page, "博士办公室", "控制中枢");
  for (let i = 0; i < 3; i++) await chat();

  await page.getByRole("button", { name: "行动记录" }).click();
  const history = page.getByRole("dialog", { name: "行动记录" });
  const lines = await history
    .locator('.er-packet[data-packet="story"]')
    .filter({ hasText: "你与阿米娅交谈了一会儿。" })
    .locator(".er-story-body")
    .allInnerTexts();

  assert.equal(lines.length, 7);
  assert.ok(new Set(lines).size >= 5, `expected >= 5 distinct replies, got ${new Set(lines).size}`);
  for (let i = 1; i < lines.length; i++) assert.notEqual(lines[i], lines[i - 1]);
  assert.ok(lines.some((line) => /凯尔希医生教导过我|作为罗德岛的领导者/.test(line)));
  assert.ok(lines.some((line) => !/凯尔希医生教导过我|作为罗德岛的领导者/.test(line)));
});

async function showDialogue(page: Page, lines: readonly string[]) {
  const story = lines.map((text) => ({ kind: "text", text }));
  await page.route("**/rpc", async (route) => {
    const response = await route.fetch();
    const frame = (await response.json()) as Frame;
    const packets = frame.packets.map((p) => (p.kind === "story" && p.story?.length ? { ...p, story } : p));
    await route.fulfill({ response, json: { ...frame, packets } });
  });
}

test("quoted dialogue pages with its narration and retains the original paragraphs in history", async (t) => {
  const page = await openGame(t);
  await travel(page, "食堂", "生活娱乐区");
  const lines = [
    "博士放下手中的文件，语气温和地问道：“最近工作还适应吗？”",
    "“一切都还好，博士。”她抬起头。",
    "博士点了点头。",
    "博士说：“那就好，如果有任何问题，一定要及时告诉我，不用觉得不好意思。”",
    "阿米娅微微一笑，轻声回答道：“谢谢您，博士，我会的。”",
    "两人继续聊了些工作上的事情。",
  ];
  await showDialogue(page, lines);
  await choose(page, "聊天");
  const log = page.getByRole("log");
  const paragraphs = log.locator(".er-story-body p");
  assert.deepEqual(await paragraphs.allTextContents(), lines);
  const quote = paragraphs.first().getByText("“最近工作还适应吗？”", { exact: true });
  assert.ok(
    (await quote.evaluate((el) => Number(getComputedStyle(el).fontWeight))) >
      (await paragraphs.first().evaluate((el) => Number(getComputedStyle(el).fontWeight))),
  );
  for (const viewport of [
    { width: 1440, height: 900 },
    { width: 390, height: 844 },
  ]) {
    await page.setViewportSize(viewport);
    await paragraphs.first().scrollIntoViewIfNeeded();
    let seen = 0;
    while (seen < lines.length) {
      const visible = await log.evaluate((el) => {
        const box = el.getBoundingClientRect();
        return Array.from(el.querySelectorAll(".er-story-body p")).flatMap((p) => {
          const rect = p.getBoundingClientRect();
          if (rect.top >= box.bottom - 1 || rect.bottom <= box.top + 1) return [];
          return [rect.top >= box.top - 1 && rect.bottom <= box.bottom + 1 ? p.textContent : "cut"];
        });
      });
      assert.ok(visible.length > 0);
      if (!seen && viewport.width === 1440) assert.ok(visible.length > 1);
      assert.deepEqual(visible, lines.slice(seen, seen + visible.length));
      seen += visible.length;
      if (seen < lines.length) await log.click();
    }
  }
  await page.locator(".er-result").click({ position: { x: 8, y: 3 } });
  await log.waitFor({ state: "hidden" });
  await page.getByRole("button", { name: "行动记录" }).click();
  const history = page.getByRole("dialog", { name: "行动记录" });
  assert.deepEqual(await history.locator(".er-round").last().locator(".er-story-body p").allTextContents(), lines);
});

test("dialogue stays emphasized across paragraphs until the closing quote", async (t) => {
  const page = await openGame(t);
  await travel(page, "食堂", "生活娱乐区");
  const first = "“博士，是有任何疑惑吗？";
  const last = "还是说失去记忆的你，对每个人都有强烈且平等的好奇？”";
  const lines = [
    first,
    `${last}她问。`,
    "你当然好奇。",
    "她说：「第一句。",
    "第二句。",
    "第三句。」她停下来。",
    "“这句缺少后引号。",
    "旁白。",
  ];
  await showDialogue(page, lines);
  await choose(page, "聊天");
  const paragraphs = page.getByRole("log").locator(".er-story-body p");
  assert.deepEqual(await paragraphs.allTextContents(), lines);
  const quotes = await paragraphs.locator(".er-quote").allTextContents();
  assert.deepEqual(quotes, [first, last, "「第一句。", "第二句。", "第三句。」"]);
});

test("small screens keep the face visible and page through each line and the summary once", async (t) => {
  const page = await openGame(t);
  await travel(page, "食堂", "生活娱乐区");
  const lines = [
    "博士放下手中的文件，目光转向站在面前的阿米娅，嘴角微微上扬，语气温和地问道：“最近工作还适应吗？有没有什么需要我帮忙的地方？”",
    "“博士早上好。我还好，就是很多事情还需要您多多指导，您不用担心我，我会努力尽快适应的。”阿米娅的声音很轻，带着一丝少女特有的软糯，她努力想表现得自信一些。",
    "博士看着她略显局促的模样，微微一笑，起身走到桌前，轻轻地拍了拍桌子，示意她放松一些，然后继续和她进行简单的沟通，让阿米娅不要太紧张，慢慢适应就好。".repeat(
      2,
    ),
  ];
  await showDialogue(page, lines);
  for (const viewport of [
    { width: 568, height: 320 },
    { width: 390, height: 844 },
  ]) {
    await page.setViewportSize(viewport);
    await choose(page, "聊天");
    const log = page.getByRole("log");
    await log.waitFor();
    const image = await page.locator(".er-person img").first().boundingBox();
    const reader = await page.locator(".er-result").boundingBox();
    assert.ok(image && reader && reader.y >= image.y + image.height / 2);
    let read = "";
    let summaries = 0;
    for (let i = 0; i < 20 && (await log.isVisible()); i++) {
      const visible = await log.evaluate((el) => {
        const box = el.getBoundingClientRect();
        const inside = (rect: DOMRect) => rect.top >= box.top - 1 && rect.bottom <= box.bottom + 1;
        const summary = el.querySelector(".er-deltas");
        const range = new Range();
        let text = "";
        for (const paragraph of el.querySelectorAll(".er-story-body p")) {
          const walker = document.createTreeWalker(paragraph, NodeFilter.SHOW_TEXT);
          for (let node = walker.nextNode(); node; node = walker.nextNode()) {
            const value = node.textContent ?? "";
            for (let index = 0; index < value.length; index++) {
              range.setStart(node, index);
              range.setEnd(node, index + 1);
              if (inside(range.getBoundingClientRect())) text += value[index];
            }
          }
        }
        return { text, summary: summary && inside(summary.getBoundingClientRect()) };
      });
      assert.ok(visible.text);
      if (!read) assert.ok(visible.text.includes("最近工作还适应吗？有没有什么需要我帮忙的地方？"));
      assert.match(visible.text, /[。！？，”]$/u);
      read += visible.text;
      if (visible.summary) {
        assert.equal(read, lines.join(""));
        summaries++;
      }
      await log.click();
    }
    assert.equal(read, lines.join(""));
    assert.equal(summaries, 1);
    assert.equal(await log.count(), 0);
  }
});
