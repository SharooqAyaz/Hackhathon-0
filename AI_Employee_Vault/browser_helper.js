/**
 * Browser helper for LinkedIn automation via Playwright.
 *
 * Called as a subprocess by the Python MCP server.
 *
 * Usage:
 *   node browser_helper.js linkedin_post "<content>"
 *   node browser_helper.js screenshot "<url>"
 *   node browser_helper.js login
 *
 * Output: JSON result on stdout.
 */

const { chromium } = require("playwright");
const path = require("path");
const fs = require("fs");

const PROFILE_DIR = path.join(__dirname, "state", "browser_profile");
const STATE_DIR = path.join(__dirname, "state");

async function launchBrowser(headless = true) {
  fs.mkdirSync(PROFILE_DIR, { recursive: true });
  const context = await chromium.launchPersistentContext(PROFILE_DIR, {
    headless,
    viewport: { width: 1280, height: 900 },
    args: ["--disable-blink-features=AutomationControlled"],
  });
  return context;
}

async function linkedinPost(content, dryRun = false) {
  if (content.length > 3000) {
    return { success: false, error: "Content exceeds 3000 chars" };
  }

  const context = await launchBrowser(false);
  const page = context.pages()[0] || (await context.newPage());

  try {
    await page.goto("https://www.linkedin.com/feed/", {
      waitUntil: "domcontentloaded",
      timeout: 30000,
    });
    await page.waitForTimeout(3000);

    // Click "Start a post"
    const startBtn = page
      .locator("button.share-box-feed-entry__trigger")
      .first();
    await startBtn.click();
    await page.waitForTimeout(2000);

    // Type content
    const editor = page
      .locator("div.ql-editor[contenteditable='true']")
      .first();
    await editor.click();
    await editor.fill(content);
    await page.waitForTimeout(1000);

    if (dryRun) {
      return {
        success: true,
        dry_run: true,
        message: "Post drafted but not submitted (dry-run)",
      };
    }

    // Click Post
    const postBtn = page
      .locator("button.share-actions__primary-action")
      .first();
    await postBtn.click();
    await page.waitForTimeout(3000);

    return { success: true, message: "Post published successfully" };
  } catch (e) {
    return { success: false, error: String(e) };
  } finally {
    await context.close();
  }
}

async function screenshot(url) {
  const context = await launchBrowser(true);
  const page = context.pages()[0] || (await context.newPage());

  try {
    await page.goto(url, { waitUntil: "domcontentloaded", timeout: 30000 });
    await page.waitForTimeout(2000);

    const timestamp = new Date().toISOString().replace(/[:.]/g, "-");
    const screenshotPath = path.join(
      STATE_DIR,
      `screenshot_${timestamp}.png`
    );
    await page.screenshot({ path: screenshotPath, fullPage: true });

    return { success: true, path: screenshotPath };
  } catch (e) {
    return { success: false, error: String(e) };
  } finally {
    await context.close();
  }
}

async function login() {
  console.error("Opening browser for LinkedIn login...");
  console.error("Please log in, then close the browser window when done.");

  const context = await launchBrowser(false);
  const page = context.pages()[0] || (await context.newPage());
  await page.goto("https://www.linkedin.com/login");

  // Wait for all pages to close (user closes the browser)
  await new Promise((resolve) => {
    context.on("close", resolve);
    // Also check periodically in case close event is missed
    const interval = setInterval(() => {
      if (context.pages().length === 0) {
        clearInterval(interval);
        resolve();
      }
    }, 1000);
  });

  return { success: true, message: "Login session saved to browser profile" };
}

// ── Main ────────────────────────────────────────────────────────────────

async function main() {
  const command = process.argv[2];
  let result;

  switch (command) {
    case "linkedin_post": {
      const content = process.argv[3] || "";
      const dryRun = process.argv.includes("--dry-run");
      result = await linkedinPost(content, dryRun);
      break;
    }
    case "screenshot": {
      const url = process.argv[3] || "";
      result = await screenshot(url);
      break;
    }
    case "login": {
      result = await login();
      break;
    }
    default:
      result = {
        success: false,
        error: `Unknown command: ${command}. Use: linkedin_post, screenshot, login`,
      };
  }

  // Output result as JSON on stdout
  process.stdout.write(JSON.stringify(result) + "\n");
}

main().catch((e) => {
  process.stdout.write(JSON.stringify({ success: false, error: String(e) }) + "\n");
  process.exit(1);
});
