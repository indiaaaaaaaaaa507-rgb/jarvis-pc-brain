# Jarvis Smart for Windows

PC-Brain 0.5.0 works with the Jarvis Smart Live 0.6.0 overlay. Keep the two projects next to each other. The desktop executable uses the PC-Brain Python environment.

## नया वर्ज़न कैसे चलाएँ

पुराना HUD चल रहा हो तो उसके tray menu में **Exit Jarvis** चुनें ताकि नए HUD को hotkeys मिल सकें। Desktop पर **Jarvis Smart Live** खोलें और Resume दबाएँ। Brave में अपना YouTube tab सामने रखकर Ctrl+Alt+J दबाएँ और `Brave mein YouTube pe new songs search karo` लिखकर चलाएँ। Codex या Antigravity में पहले से चल रहे PC-Brain server को reconnect करें। इन apps के अपने browser tools Jarvis की settings से अलग चलते हैं।

## रोज़ के काम

HUD पर Resume दबाएँ। Ctrl+Alt+J से Run खोलें। एक बार में एक command लिखें। ऐप का नाम देने से Jarvis सही विंडो चुन सकता है।

| Command | क्या होगा |
| --- | --- |
| `engine status` | C# के दोनों workers का connection जाँचेगा। |
| `Notepad kholo` | Notepad launch करेगा। |
| `Notepad me select all and copy karo` | Ctrl+A और Ctrl+C भेजेगा। Clipboard में बदलाव जाँचेगा, उसका text पढ़े बिना। |
| `Chrome me naya tab kholo` | Chrome में Ctrl+T भेजेगा। |
| `previous tab in Chrome` | Ctrl+Shift+Tab भेजेगा। |
| `find on page installation in Chrome` | Ctrl+F के बाद search box पहचानने पर ही text लिखेगा। |
| `read page about installation in Chrome` | मौजूदा UI से विषय से जुड़ी पंक्तियाँ चुनेगा। |
| `scan page for installation in Chrome` | ज़रूरत पर तीन बार तक नीचे scroll करेगा। हर बार नया view पढ़ेगा। |
| `Telegram mein Snow ko mark karo` | एक साफ़ match मिलने पर box दिखाएगा। इससे chat नहीं खुलेगी। |
| `Brave mein YouTube pe new songs search karo` | Brave में YouTube के search box पर cursor ले जाकर क्लिक करेगा, लिखेगा और नतीजों का पता व शीर्षक जाँचेगा। |
| `google Windows UI Automation` | सामने खुले Brave, Chrome या Edge में Google के search box से खोजेगा। |
| `google Windows UI Automation and explain` | केवल Google के results और उनसे मिले public sources से अंश लाएगा। |
| `research Windows UI Automation` | Google से शुरू करेगा। ज़रूरत पर Microsoft Learn और Wikipedia आज़माएगा। |

Run स्थानीय नियम और चुने हुए वाक्यांश इस्तेमाल करता है। पूरी तरह खुली बातचीत के लिए Codex या Antigravity में Jarvis tool इस्तेमाल करें। जवाब में छोटा सार और links माँगें। नया server लोड करने के लिए पहले से खुले host को MCP reconnect या restart करना पड़ सकता है।

## Design and limits

- Interactive YouTube and Google searches require the Live Windows view worker and an open Brave, Chrome or Edge window. Jarvis prefers the foreground browser or a unique matching window. If it cannot identify a tab or field reliably, select the intended tab yourself and try again. A missing site can be opened from its homepage in a new tab. Normal searches never fall back to launching a results link. Explicit filtered URLs, other deep links and research commands have separate paths.
- The HUD follows the Windows pointer during input. Search checks the target at the click, confirms the tab and focused field, verifies the typed value locally and sends Enter once. A results URL and page title matching the query confirm navigation. This does not verify individual videos or search rankings. If submission is uncertain, inspect the results before trying again.

- Local shortcuts and automated research do not call a language model. The chat host may spend tokens interpreting a request or explaining excerpts. Research sends the public query to the selected providers, makes at most two source-page attempts, and returns at most three labeled excerpts. Results may include snippets. No query is read from the clipboard. Keep private data out of public queries.
- For explicit background research, a temporary, isolated Playwright session searches Google. It does not share existing tabs, credentials or cookies. A challenge pauses automated Google attempts in the current worker for five minutes. Explicit Google-only queries do not switch providers. The source reader accepts only public HTTPS pages with certificate verification and a bounded response.
- The Python host runs matching, window checks, task steps, explanations of failures, pause checks and the writer mutex. The two C# workers use separate, private named pipes bound to their parent process. The view worker gets UI Automation properties in bulk and tracks changes to the last window. The action worker validates the foreground window and event age before SendInput. The Python adapter remains available when the engine cannot start. An uncertain key or mouse press is never retried automatically.
- Evidence is bounded. A visible match does not establish full-document coverage. Where apps expose limited accessibility information, reading may return NO_EVIDENCE. Marking can fall back to local OCR. The input result distinguishes key delivery from app effects. A changed clipboard sequence cannot prove that every character was copied.
- Text longer than 2,000 characters and multiline text use a single write to a compatible, empty, focused UI Automation ValuePattern editor. The limit is 65,536 characters. Readback compares the normalized length and text digest. This path never presses Enter. An incompatible or nonempty field requires manual review.
- A new app session starts paused. Resume is a user action. Ctrl+Alt+X controls pause, and double Esc interrupts. Existing consent, protected-window and elevated-window checks remain in the execution path.

## Build and test

Use PowerShell from the PC-Brain folder with the project's Python 3.12 environment and .NET 9 Windows Desktop SDK. The executable is x64 on this laptop. The overlay is packaged separately to leave the previous executable available.

```powershell
dotnet build native -c Release
.venv\Scripts\python.exe -m pytest -q
Set-Location ..\antigravity-skydive
.venv\Scripts\python.exe scripts\build_exe.py --live
.\scripts\create_shortcut.ps1 -Live
.venv\Scripts\python.exe -m pytest -q tests
.venv\Scripts\python.exe scripts\verify_hosts.py
```

Run packaged QA without another HUD holding the global shortcuts. It opens temporary test overlays. The two build folders are `native/bin/Release/net9.0-windows` and `../antigravity-skydive/dist/JarvisSmartLive`. For backend diagnostics set `JARVIS_WINDOWS_ENGINE=python` in the launching process. This disables the native browser probe. To roll back the overlay, quit the new HUD and launch `dist/JarvisSmart/JarvisSmart.exe`. Both overlays share the PC-Brain source.

### Implementation references

- [Microsoft UI Automation caching](https://learn.microsoft.com/en-us/dotnet/framework/ui-automation/use-caching-in-ui-automation) and [threading model](https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-threading)
- [SendInput and Windows integrity restrictions](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-sendinput)
- [Playwright network interception](https://playwright.dev/python/docs/network) and [locators](https://playwright.dev/python/docs/locators)
- [MediaWiki search API](https://www.mediawiki.org/wiki/API:Search)
