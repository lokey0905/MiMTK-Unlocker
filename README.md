# MiMTK-Unlocker

用自己的 RSA 金鑰解鎖 Xiaomi／MTK 裝置的 Bootloader。

做法是用 [lkpatcher](tools/lkpatcher) 把 Stock LK 裡的 OEM Unlock 公鑰換成
你自己的，並繞過 cert2 驗證；透過 BROM／Preloader 或 temp root `dd` 把修改後
的 LK 寫進裝置，再用你的私鑰簽 Token，走正常的 `fastboot oem unlock`。

## 準備

- Windows 10 以上 + Python 3.10 以上
- Git（選用）
- `adb.exe`、`fastboot.exe`（Android Platform Tools）：`fastboot.exe` 放在專案
  目錄或加入 PATH
- 未修改過的 Stock `lk.img`，版本要和裝置目前 slot 上的韌體相同
- 一把 RSA-2048 私鑰，存成專案目錄下的 `private.key`
- 寫入 LK 的方式，二選一：
  - BROM／Preloader：[mtkclient](https://github.com/bkerler/mtkclient) 或 SP Flash Tool
  - 裝置上有 temp root shell

## 安裝

有 Git：

```powershell
git clone --recurse-submodules https://github.com/lokey0905/MiMTK-Unlocker.git
cd MiMTK-Unlocker
.\install_dependencies.bat
```

沒有 Git：在 GitHub 頁面按 **Code → Download ZIP**，解壓縮後在資料夾裡執行
`.\install_dependencies.bat`。

`install_dependencies.bat` 會安裝 Python 依賴和 `tools/lkpatcher`。
`tools/lkpatcher` 是空的時候，有 Git 就用 submodule 拉；沒有 Git 或專案是
ZIP 下載的，就用 Windows 內建的 `curl` 和 `tar` 直接從 GitHub 下載
lkpatcher。

## 產生私鑰

還沒有私鑰的話，用 OpenSSL 產生一把：

```powershell
openssl genrsa -out private.key 2048
```

沒有 OpenSSL 也可以直接用已安裝的 `cryptography`：

```powershell
py -3 -c "from cryptography.hazmat.primitives.asymmetric import rsa; from cryptography.hazmat.primitives import serialization as s; k=rsa.generate_private_key(65537,2048); open('private.key','wb').write(k.private_bytes(s.Encoding.PEM,s.PrivateFormat.TraditionalOpenSSL,s.NoEncryption()))"
```

私鑰不能設密碼。

## 使用

整個流程分四步：

1. 確認目前 slot
2. 修補 LK
3. 透過 BROM／Preloader 或 temp root 寫入 LK
4. 進 Fastboot 執行解鎖

下面的指令都以 `lk_a` 為例。

### 1. 確認目前 slot

開機狀態用 adb：

```powershell
adb shell getprop ro.boot.slot_suffix
```

在 Fastboot 模式：

```powershell
fastboot getvar current-slot
```

| 結果 | 要寫入的分區 |
|---|---|
| `_a` 或 `a` | `lk_a` |
| `_b` 或 `b` | `lk_b` |
| 沒有值／不支援 | `lk`（非 A/B 機型） |

拿來修補的 Stock `lk.img` 要對應這個 slot 上的韌體版本。OTA 後兩個 slot
的版本可能不同，別拿錯。

### 2. 修補 LK

```powershell
py -3 .\xiaomi_unlock_min.py prepare "D:\ROM\images\lk.img"
```

腳本會從 `private.key` 導出公鑰，用 lkpatcher 替換公鑰並重建 cert2，產生：

```text
unlock-output/
├─ lk-xiaomi-unlock.img          # 修補後的 LK
└─ xiaomi-unlock-manifest.json   # Stock／修補後 LK 的大小、SHA-256、公鑰指紋
```

輸入必須是未修改的 Stock LK。lkpatcher 找不到原廠公鑰時會回報
`Stock RSA modulus must occur exactly once ... found 0`，通常代表這個 LK
已經被修補過，或不是 Xiaomi 的 LK。

| 選項 | 說明 |
|---|---|
| `--private-key FILE` | 從這把私鑰導出公鑰，預設 `private.key` |
| `--public-key FILE` | 直接使用指定的 RSA-2048 公鑰 |
| `-o`, `--output FILE` | 修補後 LK 的輸出路徑 |
| `--manifest FILE` | manifest 路徑，要和修補後的 LK 放在同一個資料夾 |
| `--cert-bypass` | `override`（預設）或 `wrap` |
| `--force-output` | 覆寫既有的輸出 |

### 3. 寫入修補後的 LK

#### 方式 A：BROM／Preloader（mtkclient）

關機後按住音量鍵接上 USB，讓裝置進入 BROM 或 Preloader 模式，然後：

```powershell
python mtk.py w lk_a unlock-output\lk-xiaomi-unlock.img
```

用 SP Flash Tool 的話，在 scatter 裡只勾選 LK 分區、指定
`unlock-output\lk-xiaomi-unlock.img`，用 Download Only 寫入。

較新的 Xiaomi 機型 BROM 可能需要 DA 授權，請依你的機型準備對應的 DA／
auth 檔案。

#### 方式 B：temp root `dd`

```powershell
adb push unlock-output\lk-xiaomi-unlock.img /data/local/tmp/lk-patched.img
adb shell
```

在裝置上取得 root shell 後，先備份原本的 LK：

```sh
dd if=/dev/block/by-name/lk_a of=/data/local/tmp/lk-stock-backup.img
chmod 0644 /data/local/tmp/lk-stock-backup.img
```

之後在電腦上用 `adb pull /data/local/tmp/lk-stock-backup.img` 拉回來保存。

寫入：

```sh
dd if=/data/local/tmp/lk-patched.img of=/dev/block/by-name/lk_a bs=4096
sync
```

剛寫完直接讀，可能讀到的是 page cache 裡的資料而不是 flash 上實際的內容，
SHA-256 相符也可能是假陽性。重開機後再讀回一次比較穩妥（temp root 需要
重新取得）：

```sh
head -c $(stat -c %s /data/local/tmp/lk-patched.img) /dev/block/by-name/lk_a | sha256sum
sha256sum /data/local/tmp/lk-patched.img
```

兩個 SHA-256 一樣就是寫進去了，也會等於 prepare 印出的 `Patched SHA-256`。

不想重開機的話，也可以用 `iflag=direct` 跳過快取直接讀 flash：

```sh
size=$(stat -c %s /data/local/tmp/lk-patched.img)
dd if=/dev/block/by-name/lk_a bs=4096 count=$(( (size + 4095) / 4096 )) iflag=direct | head -c $size | sha256sum
```

`dd` 回報 `Invalid argument` 的話，代表這台裝置不支援這種讀法，改用重開機確認。

找不到 `/dev/block/by-name/` 的話，改用
`/dev/block/platform/bootdevice/by-name/`。

**備註：當前 slot 的分區有保護**

部分裝置會保護目前正在使用的 slot 分區。`dd` 寫不進去、重開後讀回的
SHA-256 不符，或 `run_unlock_min.bat` 送出的簽章不被接受時，可能就是這個
情況，需要額外處理。例如目前是 slot a，可以改寫入另一個 slot：

```sh
dd if=/data/local/tmp/lk-patched.img of=/dev/block/by-name/lk_b bs=4096
sync
```

再進 Fastboot 切換到 b，從 b 的 LK 執行解鎖：

```powershell
adb reboot bootloader
```

```powershell
fastboot set_active b
```

```powershell
fastboot reboot bootloader
```

```powershell
fastboot getvar current-slot
```

確認 `current-slot` 是 `b` 之後，照第 4 步執行 `.\run_unlock_min.bat`。

- 這時修補用的 Stock LK 要對應 slot b 上的韌體版本，不是 slot a 的。
- `set_active` 切換的是整個 Android slot，不只 LK；之後開機會用 slot b 的系統。
- 上鎖狀態下能不能切換 slot 依裝置而定，目前觀察到的 MTK 機型都允許。

### 4. 解鎖

重開進 Fastboot：

```powershell
adb reboot bootloader
```

然後執行：

```powershell
.\run_unlock_min.bat
```

腳本會取得 Token、用 `private.key` 簽章並在本機驗證，輸入 `yes` 確認後執行
`fastboot stage` + `fastboot oem unlock`。

`unlock-output` 裡有 prepare 產生的 manifest 時，會先核對 `private.key` 和
修補 LK 用的是同一把金鑰；沒有 manifest（例如 LK 是在別台電腦修補的）也能
直接解鎖。

解鎖會清除 userdata，請先備份。

## 注意事項

- Stock LK 必須和裝置目前 slot 的版本一致，否則寫入後可能無法開機。
- 寫入前先確認能透過 BROM 刷回 Stock LK，LK 有問題時才救得回來。
- 解鎖後若刷回官方 LK，官方公鑰無法驗證你的簽章，裝置可能回到鎖定狀態。
- `private.key`、`signature.bin` 與映像檔都已列入 `.gitignore`，不要把私鑰
  提交出去。

## 測試

```powershell
py -3 -m unittest discover -s tests -v
```
