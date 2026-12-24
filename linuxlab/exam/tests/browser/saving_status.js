// Drives the candidate's exam page in Chromium for
// test_saving_status_in_a_browser.py: what the page says about saving
// while answers are typed, refused, waiting for the network and saved.
//
//   node saving_status.js '<plan as JSON>'
//
// The plan names the page, the sign-in and one scenario. The driver prints
// one JSON line per message: {"pause": name} when the test should look at
// the Node (it goes on at the next line on stdin), and at the end
// {"done": observations}. Every change of the page's save status and of
// the note beside each question is in observations.history.
const { chromium } = require("playwright");
const readline = require("readline");

const plan = JSON.parse(process.argv[2]);
const ALL_SAVED = "Mọi câu trả lời đã được lưu.";

const lines = [];
const waiting = [];
readline.createInterface({ input: process.stdin }).on("line", (line) => {
  const next = waiting.shift();
  if (next) {
    next(line);
  } else {
    lines.push(line);
  }
});
const pause = (name) => {
  console.log(JSON.stringify({ pause: name }));
  return new Promise((resolve) => {
    if (lines.length) {
      resolve(lines.shift());
    } else {
      waiting.push(resolve);
    }
  });
};

(async () => {
  const browser = await chromium.launch();
  const context = await browser.newContext({ extraHTTPHeaders: { "X-Forwarded-Proto": "https" } });
  await context.addCookies([
    { name: "linuxlab_exam_workstation", value: plan.workstation_token, url: plan.base },
  ]);
  // Every state the page shows, from the first moment of each load.
  await context.exposeFunction("linuxlabSeen", (snapshot) => history.push(snapshot));
  await context.addInitScript(() => {
    document.addEventListener("DOMContentLoaded", () => {
      const paper = document.getElementById("linuxlab-exam-paper");
      if (!paper) {
        return;
      }
      const look = () => {
        const notes = {};
        paper.querySelectorAll("[data-question]").forEach((article) => {
          notes[article.dataset.questionType] =
            article.querySelector("[data-saved-for]").textContent;
        });
        window.linuxlabSeen({
          status: document.getElementById("linuxlab-exam-save-status").textContent,
          notes,
        });
      };
      new MutationObserver(look).observe(paper, {
        childList: true,
        characterData: true,
        subtree: true,
      });
    });
  });
  const history = [];
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const dialogs = [];
  let acceptDialogs = false;
  page.on("dialog", async (dialog) => {
    dialogs.push(dialog.message());
    await (acceptDialogs ? dialog.accept() : dialog.dismiss());
  });

  await page.goto(plan.base + plan.check_in);
  await page.fill("[name=candidate_number]", plan.candidate_number);
  await page.fill("[name=access_code]", plan.access_code);
  await Promise.all([page.waitForNavigation(), page.click("button[type=submit]")]);
  await page.waitForSelector("#linuxlab-exam-paper");

  const question = (type) => page.locator(`article[data-question-type="${type}"]`);
  const field = (type) => question(type).locator("input[type=text]");
  const status = () => page.textContent("#linuxlab-exam-save-status");
  const note = (type) => question(type).locator("[data-saved-for]").textContent();
  const noteSays = (type, text) =>
    page.waitForFunction(
      ([type, text]) =>
        document
          .querySelector(`article[data-question-type="${type}"] [data-saved-for]`)
          .textContent.includes(text),
      [type, text],
    );
  const statusSays = (text) =>
    page.waitForFunction(
      (text) => document.getElementById("linuxlab-exam-save-status").textContent.includes(text),
      text,
    );
  const settled = () =>
    page.waitForFunction(
      (text) => document.getElementById("linuxlab-exam-save-status").textContent === text,
      ALL_SAVED,
    );
  const write = async (type, text) => {
    await field(type).fill(text);
    await field(type).blur();
  };
  const offline = () => page.route("**/responses/", (route) => route.abort());
  const online = () => page.unroute("**/responses/");

  const scenarios = {
    // A number that is not one, then put right.
    async refused_then_put_right() {
      await write("numeric", "bảy");
      await noteSays("numeric", "Không lưu được");
      const refused = await status();
      await pause("refused");
      await write("numeric", "7213,5");
      await noteSays("numeric", "Đã lưu");
      await settled();
      const put_right = await status();
      // Another answer after all was saved: the line must not go on
      // saying so while this one is on its way.
      await question("single_choice").locator('input[value="b"]').check();
      await noteSays("single_choice", "Đã lưu");
      await settled();
      return { refused, put_right };
    },

    // A saved number stays the answer when what replaces it is refused.
    async refused_after_a_saved_answer() {
      await write("numeric", "7213,5");
      await noteSays("numeric", "Đã lưu");
      await write("numeric", "1.000,50");
      await noteSays("numeric", "Không lưu được");
      const refused = await status();
      const refused_note = await note("numeric");
      await pause("refused");
      await page.reload();
      await page.waitForSelector("#linuxlab-exam-paper");
      return { refused, refused_note, shown_after_reload: await field("numeric").inputValue() };
    },

    // While an answer is being typed nothing says that all is saved.
    async typing() {
      await field("short_answer").pressSequentially("khoa", { delay: 30 });
      const typing = await status();
      const typing_note = await note("short_answer");
      await noteSays("short_answer", "Đã lưu");
      await settled();
      return { typing, typing_note };
    },

    // The Node cannot be reached, then can again: the answer is sent again.
    async offline_then_sent_again() {
      await offline();
      await question("single_choice").locator('input[value="b"]').check();
      await statusSays("Chưa nối được tới máy chủ");
      const unreachable = await status();
      await pause("unreachable");
      await online();
      await noteSays("single_choice", "Đã lưu");
      await settled();
      return { unreachable };
    },

    // A refused number, an answer waiting for the network and one being
    // typed, all at once; then each is resolved in turn.
    async several_at_once() {
      await write("numeric", "bảy");
      await noteSays("numeric", "Không lưu được");
      await offline();
      await question("true_false").locator('input[value="false"]').check();
      await statusSays("Chưa nối được tới máy chủ");
      await field("short_answer").pressSequentially("khoa", { delay: 30 });
      const all_three = await status();
      await online();
      await noteSays("true_false", "Đã lưu");
      await noteSays("short_answer", "Đã lưu");
      const only_the_refused_is_left = await status();
      await write("numeric", "7");
      await noteSays("numeric", "Đã lưu");
      await settled();
      return { all_three, only_the_refused_is_left };
    },

    // Handing in: held back while a save waits, warned about a refused
    // answer, and sealed with the last answer the Node took.
    async hand_in() {
      await write("numeric", "7213,5");
      await noteSays("numeric", "Đã lưu");
      await write("numeric", "bảy");
      await noteSays("numeric", "Không lưu được");
      await offline();
      await question("single_choice").locator('input[value="b"]').check();
      await statusSays("Chưa nối được tới máy chủ");
      await page.click("#linuxlab-exam-hand-in button");
      const held_back = await page.textContent("#linuxlab-exam-hand-in-note");
      const dialogs_while_held_back = dialogs.length;
      await online();
      await noteSays("single_choice", "Đã lưu");
      await page.click("#linuxlab-exam-hand-in button"); // the question is answered "no"
      const still_at_work = (await page.locator("#linuxlab-exam-paper").count()) === 1;
      const before_handing_in = await status();
      acceptDialogs = true;
      await Promise.all([page.waitForNavigation(), page.click("#linuxlab-exam-hand-in button")]);
      return {
        held_back,
        dialogs_while_held_back,
        still_at_work,
        before_handing_in,
        end: await page.textContent("body"),
      };
    },

    // The time runs out while a refused answer is on the screen.
    async time_up() {
      await write("numeric", "7213,5");
      await noteSays("numeric", "Đã lưu");
      await write("numeric", "bảy");
      await noteSays("numeric", "Không lưu được");
      const refused = await status();
      await pause("refused"); // the test ends the time here
      await page.waitForFunction(() => !document.getElementById("linuxlab-exam-paper"), null, {
        timeout: 30000,
      });
      return { refused, end: await page.textContent("body") };
    },
  };

  const seen = await scenarios[plan.scenario]();
  await browser.close();
  console.log(JSON.stringify({ done: { ...seen, history, dialogs, errors } }));
  process.exit(0);
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
