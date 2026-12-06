/**
 * 自动为 Capacitor 生成的 Android 工程补充：
 * 1. 局域网明文 HTTP 通信支持（usesCleartextTraffic + network_security_config.xml）
 * 2. 手机与平板自适应（resizeableActivity="true"，支持横竖屏与分屏）
 * 3. 相机与网络权限（camera 非强制硬件，兼容无后摄平板）
 * 4. 版本号（APP_VERSION / APP_VERSION_CODE）与可选 Release Keystore 签名配置
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const mobileDir = path.resolve(__dirname, '..');
const androidDir = path.join(mobileDir, 'android');
const appDir = path.join(androidDir, 'app');
const mainDir = path.join(appDir, 'src', 'main');

if (!fs.existsSync(mainDir)) {
  console.error('Android project not found. Run `npx cap add android` first.');
  process.exit(1);
}

// 1. 写入 network_security_config.xml（允许连接家庭局域网 HTTP LearnEasy 主机）
const xmlDir = path.join(mainDir, 'res', 'xml');
fs.mkdirSync(xmlDir, { recursive: true });
fs.writeFileSync(
  path.join(xmlDir, 'network_security_config.xml'),
  `<?xml version="1.0" encoding="utf-8"?>
<network-security-config>
  <base-config cleartextTrafficPermitted="true">
    <trust-anchors>
      <certificates src="system" />
    </trust-anchors>
  </base-config>
</network-security-config>
`,
  'utf-8'
);

// 2. 修补 AndroidManifest.xml
const manifestPath = path.join(mainDir, 'AndroidManifest.xml');
let manifest = fs.readFileSync(manifestPath, 'utf-8');

if (!manifest.includes('android:usesCleartextTraffic')) {
  manifest = manifest.replace(
    '<application',
    '<application\n        android:usesCleartextTraffic="true"\n        android:networkSecurityConfig="@xml/network_security_config"\n        android:resizeableActivity="true"'
  );
}

const extraPerms = [
  '<uses-permission android:name="android.permission.ACCESS_NETWORK_STATE" />',
  '<uses-permission android:name="android.permission.CAMERA" />',
  '<uses-feature android:name="android.hardware.camera" android:required="false" />',
];
for (const perm of extraPerms) {
  if (!manifest.includes(perm)) {
    manifest = manifest.replace('</manifest>', `    ${perm}\n</manifest>`);
  }
}
fs.writeFileSync(manifestPath, manifest, 'utf-8');

// 3. 更新 build.gradle 版本号与可选签名配置
const gradlePath = path.join(appDir, 'build.gradle');
if (fs.existsSync(gradlePath)) {
  let gradle = fs.readFileSync(gradlePath, 'utf-8');
  const rawVersion = (process.env.APP_VERSION || '2.0.0').replace(/^v/i, '');
  const parts = rawVersion.split('.').map((n) => parseInt(n, 10) || 0);
  const versionCode = Number(process.env.APP_VERSION_CODE || '') || parts[0] * 10000 + (parts[1] || 0) * 100 + (parts[2] || 0) || 20000;

  gradle = gradle.replace(/versionCode\s+\d+/, `versionCode ${versionCode}`);
  gradle = gradle.replace(/versionName\s+"[^"]+"/, `versionName "${rawVersion}"`);

  if (process.env.ANDROID_KEYSTORE_PATH && !gradle.includes('signingConfigs {')) {
    const signingBlock = `
    signingConfigs {
        release {
            storeFile file(System.getenv("ANDROID_KEYSTORE_PATH"))
            storePassword System.getenv("ANDROID_KEYSTORE_PASSWORD") ?: ""
            keyAlias System.getenv("ANDROID_KEY_ALIAS") ?: ""
            keyPassword System.getenv("ANDROID_KEY_PASSWORD") ?: ""
        }
    }
`;
    gradle = gradle.replace('buildTypes {', `${signingBlock}\n    buildTypes {`);
    gradle = gradle.replace(
      /release\s*\{/,
      'release {\n            signingConfig signingConfigs.release'
    );
  }
  fs.writeFileSync(gradlePath, gradle, 'utf-8');
}

// 4. 若已生成桌面图标，将其同步为 Android 启动图标（mipmap-xxxhdpi 等）
const srcIcon = path.resolve(mobileDir, '..', 'desktop', 'assets', 'icon.png');
if (fs.existsSync(srcIcon)) {
  const resDir = path.join(mainDir, 'res');
  for (const dir of fs.readdirSync(resDir)) {
    if (!dir.startsWith('mipmap-')) continue;
    const mipDir = path.join(resDir, dir);
    for (const fname of ['ic_launcher.png', 'ic_launcher_round.png', 'ic_launcher_foreground.png']) {
      const target = path.join(mipDir, fname);
      if (fs.existsSync(target)) {
        fs.copyFileSync(srcIcon, target);
      }
    }
  }
}

console.log('Patched Android project successfully.');
