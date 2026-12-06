/**
 * 自动为 Capacitor 生成的 iOS (iPhone / iPad) 工程补充：
 * 1. ATS 局域网明文 HTTP 通信支持（NSAllowsArbitraryLoads + NSAllowsLocalNetworking）
 * 2. 本地网络、相机与相册权限文案（拍照讲解与扫码/局域网连接必需）
 * 3. iPhone / iPad 通用屏幕适配与版本号同步（APP_VERSION）
 * 4. 替换 1024x1024 不透明 AppIcon 图标
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const mobileDir = path.resolve(__dirname, '..');
const iosAppDir = path.join(mobileDir, 'ios', 'App', 'App');
const plistPath = path.join(iosAppDir, 'Info.plist');

if (!fs.existsSync(plistPath)) {
  console.error('iOS project not found. Run `npx cap add ios` first.');
  process.exit(1);
}

let plist = fs.readFileSync(plistPath, 'utf-8');

const rawVersion = (process.env.APP_VERSION || '2.0.0').replace(/^v/i, '');
const parts = rawVersion.split('.').map((n) => parseInt(n, 10) || 0);
const buildNo =
  String(
    Number(process.env.APP_VERSION_CODE || '') ||
      parts[0] * 10000 + (parts[1] || 0) * 100 + (parts[2] || 0) ||
      20000
  );

function upsertStringKey(xml, key, val) {
  const re = new RegExp(`(<key>${key}<\\/key>\\s*<string>)([^<]*)(<\\/string>)`);
  if (re.test(xml)) {
    return xml.replace(re, `$1${val}$3`);
  }
  return xml.replace(/<\/dict>\s*<\/plist>\s*$/, `\t<key>${key}</key>\n\t<string>${val}</string>\n</dict>\n</plist>\n`);
}

plist = upsertStringKey(plist, 'CFBundleDisplayName', 'LearnEasy');
plist = upsertStringKey(plist, 'CFBundleShortVersionString', rawVersion);
plist = upsertStringKey(plist, 'CFBundleVersion', buildNo);
plist = upsertStringKey(
  plist,
  'NSLocalNetworkUsageDescription',
  'LearnEasy 需要访问家庭局域网以连接电脑端 LearnEasy 服务器同步教材、试卷与错题。'
);
plist = upsertStringKey(
  plist,
  'NSCameraUsageDescription',
  'LearnEasy 需要使用相机拍摄题目或试卷，用于 AI 拍照讲解与自动批改。'
);
plist = upsertStringKey(
  plist,
  'NSPhotoLibraryUsageDescription',
  'LearnEasy 需要访问相册以选择题目图片或保存导出内容。'
);
plist = upsertStringKey(
  plist,
  'NSPhotoLibraryAddUsageDescription',
  'LearnEasy 需要将导出的图片或学习资料保存至相册。'
);

if (!plist.includes('<key>NSAppTransportSecurity</key>')) {
  const atsBlock = `\t<key>NSAppTransportSecurity</key>
\t<dict>
\t\t<key>NSAllowsArbitraryLoads</key>
\t\t<true/>
\t\t<key>NSAllowsLocalNetworking</key>
\t\t<true/>
\t</dict>
</dict>
</plist>
`;
  plist = plist.replace(/<\/dict>\s*<\/plist>\s*$/, atsBlock);
}

fs.writeFileSync(plistPath, plist, 'utf-8');

// 同步 iOS AppIcon（优先使用不透明 1024x1024 icon-ios.png）
const iconIos = path.resolve(mobileDir, '..', 'desktop', 'assets', 'icon-ios.png');
const iconPng = path.resolve(mobileDir, '..', 'desktop', 'assets', 'icon.png');
const srcIcon = fs.existsSync(iconIos) ? iconIos : iconPng;
const iconSetDir = path.join(iosAppDir, 'Assets.xcassets', 'AppIcon.appiconset');
if (fs.existsSync(srcIcon) && fs.existsSync(iconSetDir)) {
  const targetIcon = path.join(iconSetDir, 'AppIcon-512@2x.png');
  fs.copyFileSync(srcIcon, targetIcon);
}

console.log(`Patched iOS project successfully (v${rawVersion} build ${buildNo}).`);
