// electron-builder afterPack hook: ad-hoc sign the freshly packed .app so it can
// launch on Apple Silicon (macOS refuses unsigned arm64 bundles with modified resources).
const { execFileSync } = require("child_process");
const path = require("path");
const fs = require("fs");

async function afterPack(context) {
  if (context.electronPlatformName !== "darwin") return;
  const appPath = path.join(context.appOutDir, `${context.packager.appInfo.productFilename}.app`);
  if (!fs.existsSync(appPath)) return;
  console.log(`  • ad-hoc signing  app=${appPath}`);
  execFileSync("codesign", ["--force", "--deep", "--sign", "-", appPath], { stdio: "inherit" });
}

module.exports = afterPack;
module.exports.default = afterPack;
