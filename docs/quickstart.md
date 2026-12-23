# Quickstart

This guide gets you started with TextMoney on Android or a desktop computer.
No TextMoney sign-up or internet connection is needed to record your finances;
the check for new versions in Settings is optional and off by default.

## On a phone (Android)

1. Open the [latest release](https://github.com/pioneer/textmoney/releases/latest)
   and download the APK for your phone. `arm64-v8a` is right for most modern
   phones. If you are unsure which file to choose, see
   [Android installation notes](platform-notes.md#android).
2. Open the downloaded APK and follow Android's prompts to install TextMoney.
3. Open TextMoney. The setup assistant starts and asks where to keep your
   records. Use a local folder that stays available on your phone; a cloud-only
   folder or the Download folder itself is not suitable. Allow access when
   Android asks.

## On a desktop computer (Windows or Linux)

1. Open the [latest release](https://github.com/pioneer/textmoney/releases/latest)
   and download the file for your computer:
   - **Windows:** Download and open `TextMoney-...-windows-x64-setup.exe`, then
     follow the installer. Open TextMoney from the Start Menu.
   - **Linux:** Download `TextMoney-...-x86_64.AppImage`, make it executable,
     then open it. See [Linux AppImage instructions](platform-notes.md#linux-appimage)
     if you need help making it executable.
2. When TextMoney opens, the setup assistant asks where to keep your records.
   Choose a folder you can find again, outside the app's installation folder.

## Create your first records

The setup assistant takes you from an empty folder to your first transaction.
Every step can be skipped, and everything can be changed later.

1. **Records folder:** choose **Start new records** for an empty folder, or
   **I already have records** to open your Beancount journal, whatever its name.
   Existing records open as they are; the assistant never changes them.
2. **Accounts:** tick the accounts you use, such as **Cash** and **Bank card**.
   The main currency comes from your device's region; change it if needed.
   Tap the pencil to rename an account, choose its currency or enter its
   current balance.
3. **Categories:** keep the recommended spending and income categories,
   untick the ones you do not need, or choose **Start empty**.
4. **Review:** check the summary and the start date, then choose **Create**.
   Nothing is saved before this.
5. Choose **Add your first transaction**, enter what you spent and how much,
   then save.

You can run the assistant again from **Settings → Storage → Run setup
assistant**. You can also create accounts and categories yourself under
**Accounts** and **Categories** (on a phone, under **More**).

## Optional: use your records on another device

You can use TextMoney on just one device; synchronization is not required.
To use the same records on multiple devices, follow
[Synchronization](synchronization.md) before setting it up. TextMoney does not
sync files itself: you need an external sync app to sync the whole records
folder. Wait for it to finish before editing on another device, and edit on
only one device at a time.
