# Xiaomi / MTK 開發裝置 Bootloader Unlocker

此專案是針對**自行持有的開發裝置**所製作的最小化解鎖工具。

## 適用範圍

本工具只有在下列條件全部成立時才能使用：

1. 裝置、測試權限與相關金鑰均由操作者合法持有。
2. 裝置的 LK／Bootloader 內已燒錄或整合操作者自行持有的 RSA 公鑰。
3. 目錄內的 `private.key` 是該 LK 公鑰所對應的 2048-bit RSA 私鑰。
4. 裝置支援以下專案專用流程：

```text
fastboot oem get_token
fastboot stage signature.bin
fastboot oem unlock
```

這不是小米官方解鎖工具，也不適用於一般市售裝置、未修改的原廠 LK、他人裝置或不具備對應私鑰的設備。私鑰與 LK 公鑰不匹配時，簽章不會被裝置接受。

## 重要風險

Bootloader 解鎖通常會清除 `userdata`，並可能影響 OTA、DRM、裝置完整性驗證、安全功能與保固狀態。執行前應備份資料，準備原廠映像、救磚方式及穩定的 USB 連線。

## 系統需求

- Windows 10／11
- Python 3
- Android Platform Tools 的 `fastboot.exe`
- 對應開發裝置 LK 公鑰的 `private.key`

Python 依賴：

```text
cryptography>=42.0
```

## 目錄結構

```text
xiaomi-unlock/
├─ xiaomi_unlock_min.py
├─ run_unlock_min.bat
├─ install_dependencies.bat
├─ requirements.txt
├─ README.md
├─ private.key
└─ fastboot.exe              # 可省略，若 fastboot 已加入 PATH
```

`private.key` 不應提交到公開 Git 儲存庫，也不應分享給不受信任的人員。

## 安裝

第一次使用時執行：

```bat
install_dependencies.bat
```

也可以手動安裝：

```bat
py -3 -m pip install -r requirements.txt
```

## 執行

將裝置切換到 Fastboot 模式並只連接一台裝置，然後執行：

```bat
run_unlock_min.bat
```

程式會依序執行下列檢查：

1. 尋找 `fastboot.exe`。
2. 確認目前只連接一台 Fastboot 裝置。
3. 讀取並顯示 SN 與 codename。
4. 執行 `fastboot getvar unlocked` 檢查目前解鎖狀態。
5. 只有明確讀到 `unlocked: no` 才會繼續。
6. 優先使用 `fastboot oem get_token` 取得完整 Token；必要時退回 `fastboot getvar token`。
7. 驗證 Token 的 Base64 格式。
8. 驗證 `private.key` 是 2048-bit RSA 私鑰。
9. 建立 PKCS#1 v1.5 type-1 encoded block，進行 raw RSA 私鑰運算。
10. 使用私鑰內的公鑰參數進行本機還原驗證。
11. 顯示風險及目標裝置資訊，等待操作者輸入 `yes`。
12. 在真正送出命令前再次檢查 `unlocked` 狀態。
13. 依序送出 `fastboot stage signature.bin` 與 `fastboot oem unlock`。

## 解鎖狀態保護

若回傳：

```text
unlocked: yes
```

程式會立即停止，不會取得 Token、不會產生新簽章，也不會重複傳送解鎖指令。

若無法讀取 `unlocked`，或回傳值不是可辨識的 `yes/no`、`true/false`、`1/0`、`unlocked/locked`，程式同樣會停止。這是 fail-closed 設計，避免在狀態不明時繼續操作。

## 人工確認

程式只接受完整輸入：

```text
yes
```

大小寫不拘，前後空白會被移除。其他輸入都會取消操作。

## 產生檔案

成功完成本機簽章後，程式會在專案目錄建立：

```text
signature.bin
```

此檔案是目前裝置 Token 對應的 256-byte RSA 簽章。不要假設它可跨裝置或跨 Token 重複使用。