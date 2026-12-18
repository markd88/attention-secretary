# 发布新版本

## 日常开发

日常用的稳定版和正在开发的版本互不干扰：

1. 稳定版像普通用户一样安装（`npm install -g attention-secretary` → `attention install`），数据在 `~/.attention`。
2. 改代码，跑 `.venv/bin/python -m pytest -q`。
3. `.venv/bin/python scripts/build_app.py --channel dev` 打出 `Attention Dev.app`，放进 `~/Applications` 自己用一用。它的数据在 `~/.attention-dev`，后台服务是 `ai.attention.host.dev`，和稳定版同时运行也没关系。
4. 满意了就按下面的步骤发版：改三处版本号，推 `v*` 标签，CI 发布。
5. 稳定版的关于页会提示有新版本，像普通用户一样点「更新 Attention」或运行 `attention update`。

想在开发版里用真实数据试：`.venv/bin/python scripts/copy_stable_to_dev.py`。它会停掉开发版，把 `~/.attention` 的事项、秘书设置和结果复制进 `~/.attention-dev`（原来的开发版数据移到废纸篓），把记录里指向 `~/.attention` 的路径改成指向 `~/.attention-dev`，再启动开发版。稳定版的数据只读不写，稳定版也不用退出。加 `--no-start` 则复制完不启动。注意：开发版的秘书会看到这些真实事项，别让它去推进会对外发出去的事。

打开发版之前先删掉旧的 `dist/Attention Dev.app`（构建脚本不会覆盖已有的输出），替换 `~/Applications` 里那一份前先退出开发版（⌘Q）。

发布由 GitHub Actions 自动完成（`.github/workflows/release.yml`）。打一个 `v` 开头的版本标签并推送，就会：

1. 检查标签和代码里的版本号一致；
2. 把仓库地址写进 App（`src/attention/release.py` 的 `REPOSITORY`），让「有新版本」的检查生效；
3. 分别为 Apple 芯片和 Intel 打包 `Attention.app`，再用打好的 App 跑一遍全部测试（只跑这一遍），然后生成 zip 和 DMG；
4. 用发布私钥给发布清单签名，并当场用安装器里的公钥验一遍；
5. 创建 GitHub Release，上传 App、DMG、`SHA256SUMS`、`release-manifest.json` 和签名；
6. 如果仓库设置了 `NPM_TOKEN`，把仓库地址写进 npm 包，发布 `attention-secretary`。

## 步骤

1. 改版本号，三处保持一致：
   - `src/attention/__init__.py` 的 `__version__`
   - `pyproject.toml` 的 `version`
   - `packaging/npm/package.json` 的 `version`
2. 写这一版改了什么：`src/attention/resources/release-notes/<版本>.md`，「## 中文」和「## English」下各 1～4 条，每条一句、用户看得懂的话。关于页显示它（默认折叠，按界面语言），它也是 GitHub Release 的说明；没有这个文件，打包会在第一步停下。
3. 提交，然后打标签并推送，比如 `v0.2.0`：

```bash
git tag v0.2.0 && git push origin v0.2.0
```

## 第一次发布前（仓库设置）

在 Settings → Secrets and variables → Actions 里：

- Secret `ATTENTION_RELEASE_PRIVATE_KEY`：发布私钥（PEM）。
- Variable `ATTENTION_RELEASE_KEY_ID`：这把密钥的 ID，和 `packaging/npm/release-trust.json` 里的一致。
- Secret `NPM_TOKEN`（可选）：npm 的 Automation 令牌。不加就只发 GitHub Release，不发 npm 包。

没有配置签名密钥时，发布流程会拒绝发布。

## 签名

App 只做 ad-hoc 签名，没有苹果开发者签名或公证，第一次打开需要用户在「隐私与安全性」里放行。

发布签名是另一回事：它让安装器确认下载到的东西确实是作者发布的、没被改过。

- 清单用 RSA-PSS / SHA-256 签名（RSA 3072 或 4096 位），绑定版本、文件名、架构、大小和 SHA-256。
- `packaging/npm/release-trust.json` 是随安装器发布的公钥列表，每把密钥写明适用的版本范围。安装器只信这里的公钥，下载的清单不能自己添加信任，也不能用环境变量覆盖。
- 轮换密钥：先发一个带新公钥的安装器，再用新 key_id 签之后的版本。
- 私钥只放在作者自己的安全环境和上面的 GitHub Secret 里，不提交、不放进 App 或 npm 包。
- 本地签名：`scripts/sign_release.js --directory <目录> --version <版本> --key-id <ID> --private-key <私钥文件>`，输出 `release-manifest.json`、`release-manifest.sig` 和 `SHA256SUMS`。

## 只有 npm 那一步失败时

GitHub Release 已经发出、只是 npm 没发上去（比如 token 过期）：换好 `NPM_TOKEN` 后，在 Actions 里手动运行 `publish-npm`，填入版本标签（如 `v0.1.0`）。它先核对这个 Release 的签名，再发布 npm 包。

## 旧版本

旧版本保留着。每个版本只是 git 历史上的一个标签，加上 Release 里的几个安装包（几十 MB），不需要清理。用户回退或排查问题时能找到当时的版本。

## 旧版本有安全问题时

代码不用删：修复一公开，对比就能看出旧版的问题，删代码挡不住什么。要做的是让人别再装、尽快升级：

1. **发修复版**，按上面的步骤正常发布。用户的 App 每天检查一次新版本，关于页会提示更新。
2. **GitHub 安全公告**：仓库 Security → Advisories → New draft security advisory，写明受影响的版本和修复版本，然后发布。
3. **npm 标记旧版本**：已发布超过 72 小时的版本基本删不掉，用 deprecate 标记，装旧版的人会看到警告。

```bash
npm deprecate attention-secretary@"<0.1.2" "有安全问题，请升级到 0.1.2 或更新"
```

4. **问题严重时撤下旧安装包**：在受影响版本的 Release 页面删掉 DMG 和 zip，标签和说明留着，说明里写「已撤下，请用 x.y.z」。
5. **让安装器拒绝旧版本**（需要时）：把 `packaging/npm/release-trust.json` 里这把密钥的 `min_version` 调到修复版，再发一版。安装器只装签名版本在这个范围内的版本，新的安装器就不会再装那些旧版本。已经装好的旧安装器不受影响，所以前面几步仍然要做。
