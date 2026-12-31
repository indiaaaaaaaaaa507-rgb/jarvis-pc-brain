# Jarvis Smart for Windows

PC-Brain 0.7.0 works with the Jarvis Smart Live 0.7.0 overlay. Keep the two projects next to each other. The desktop executable uses the PC-Brain Python environment.

## नया वर्ज़न कैसे चलाएँ

पुराना HUD चल रहा हो तो उसके tray menu में **Exit Jarvis** चुनें ताकि नए HUD को hotkeys मिल सकें। Desktop पर **Jarvis Smart Live** खोलें और Resume दबाएँ। Brave में अपना YouTube tab सामने रखकर Ctrl+Alt+J दबाएँ और `Brave mein YouTube pe new songs search karo` लिखकर चलाएँ। Codex या Antigravity में पहले से चल रहे PC-Brain server को reconnect करें। इन apps के अपने browser tools Jarvis की settings से अलग चलते हैं।

## रोज़ के काम

HUD पर Resume दबाएँ। Ctrl+Alt+J से Run खोलें। एक बार में एक command लिखें। ऐप का नाम देने से Jarvis सही विंडो चुन सकता है।

### Browser को बिना screenshot और OCR के चलाएँ

**एक बार में कई काम** करने के लिए Run में `batch list tabs in Brave | list toolbar | locate toolbar Address bar` लिखें। YouTube पर खोजकर Search box की जगह भी चाहिए तो `batch youtube new songs in Brave | locate field Search` चलाएँ। हर step के लिए एक ही browser रखें। खुला हुआ result सही query और title से मिल जाए तो Jarvis दुबारा टाइप नहीं करेगा।

- `Brave mein tab 2 pe jao` और `ब्रेव में टैब नंबर २ पर जाओ` दिखाई दे रहे दूसरे tab को चुनते हैं। अनदेखे या छिपे हुए tabs की गिनती अलग हो सकती है।
- `Brave mein video roko`, `play video in Brave`, `mute video in Brave` और `unmute video in Brave` तभी काम करते हैं जब YouTube के वीडियो पेज पर सही button साफ़ पहचान में आए। पहले से वही स्थिति हो तो दोबारा click नहीं होता। ये अलग commands हैं।
- एक ही नाम के दो links हों तो `list links` से पूरा नाम देखें। उदाहरण के लिए YouTube पर `Home` दो बार हो सकता है और `YouTube Home` अलग नाम से मिल सकता है।

### MCP batches and compact mode

For up to eight related steps call `jarvis_batch(steps=["list tabs in Brave", "list toolbar", "locate toolbar Address bar"], request_id="example-01")`. A YouTube or Google search or a tab selection can appear first. Use list, map, locate, focus or hover next. Only the last step may type a draft in an empty field. The batch excludes closing tabs, arbitrary clicks, sending drafts and media commands. A lookup returns at most four points per step. Use an individual list command for ten points per page.

Use one stable ID for the same operation across hosts. Use a different ID for each new operation. Check `completed`, `evidence`, `search_verified` and `submit_attempted` on a partial failure. Never retry an uncertain action without inspecting the state. The HUD creates a new ID on each manual submission. Read-only batches can run again. For batches with input, the shared local `browser_runs.sqlite3` stores hashes of the ID and plan, progress, state and timestamps. Completed records expire after seven days on subsequent writes. Interrupted or stopped records remain blocked. Previous actions are not undone. The hashes are for matching repeated requests and should be treated as local private data.

Both servers default to the full catalog. For a smaller catalog set `JARVIS_MCP_PROFILE=compact` in the launch environment of both MCP servers and reconnect. The five PC-Brain tools are `gate_status`, `jarvis`, `jarvis_batch`, `smart_action` and `inspect_screen_map`. The three overlay tools are `skydive_status`, `pause_skydive` and `confirm_action`. Remove the setting and reconnect to restore dedicated OCR, screen capture, memory, Office and other tools. The profile affects tool discovery. The shared safety gate still applies. A running MCP process retains its startup version and profile.

Sensitive-value checks cover common credential formats, labelled OTPs, some UPI handles, PAN patterns and checksum-valid Aadhaar and payment card numbers. These checks can miss private values or mask ordinary numbers. Avoid entering secrets. Memory search combines literal matches with a small local Hindi, Hinglish and English vocabulary. Project and category filters apply to both searches.

### Browser commands

Brave का profile chooser दिखने पर Jarvis `PROFILE_REQUIRED` बता सकता है। अपनी profile या Guest mode खुद चुनें। अगर किसी दूसरी app को खोलने का dialog सामने है, तो `DIALOG_OPEN` आ सकता है। Jarvis उस dialog को अपने आप स्वीकार नहीं करेगा। Search के लिए YouTube के नाम वाले Search button को प्राथमिकता मिलती है। नतीजे पहले से खुले हों तो `already_open` मिलेगा और Jarvis दोबारा नहीं लिखेगा।

Brave, Chrome या Edge में वही profile सामने रखें जिस पर काम करना है। सीधे काम का नाम दे सकते हैं। पहले map खोलने की ज़रूरत नहीं है। नाम समझ न आए तो `browser map in Brave` या `list buttons in Brave` चलाएँ। किसी control के बाद लिखे दो अंक उसकी स्क्रीन पर बीच की जगह हैं। इन्हें पुराने पेज पर दोबारा इस्तेमाल न करें।

| Run या MCP में command | क्या होगा |
| --- | --- |
| `browser map in Brave` | Tabs, toolbar, sidebar और page के controls गिनेगा और कुछ नाम व जगह दिखाएगा। |
| `ब्रेव में टैब दिखाओ` | खुले हुए दिखाई देने वाले tabs और चुने हुए tab की सूची देगा। |
| `list links page 2 in Chrome` | इसी view के अगले दस links तक दिखाएगा। पेज scroll नहीं होगा। |
| `list fields in Edge` | पेज के दिखाई देने वाले text fields और combo boxes दिखाएगा। |
| `locate toolbar Address bar in Brave` | Address bar की सही जगह बताएगा। |
| `hover button Next in Chrome` | Pointer को सही button तक ले जाएगा और उसकी पहचान फिर से जाँचेगा। |
| `Brave mein YouTube tab pe jao` | एक ही match मिलने पर tab चुनेगा और selection जाँचेगा। |
| `Brave mein Search box par click karo` | Search field पर क्लिक करके focus जाँचेगा। |
| `ब्रेव में सर्च बॉक्स में नए गाने लिखो` | खाली field में लिखेगा और text जाँचेगा। Enter नहीं दबाएगा। |
| `type hello into field Search in Chrome` | केवल खाली Search field में draft लिखेगा। |
| `click link Getting Started in Edge` | ठीक इसी नाम का link एक बार खोलेगा और navigation जाँचेगा। |
| `click toolbar Back in Brave` | Browser के Back button का इस्तेमाल करेगा। |
| `close tab Smash Karts in Brave` | पूरा नाम मिलने पर उसी tab का Close button ढूँढेगा। आखिरी tab बंद नहीं करता। |

अगर कई controls के नाम एक जैसे हैं तो Jarvis रुक जाएगा। `list toolbar`, `list tabs`, `list buttons`, `list links`, `list fields` या `list controls` से सही नाम देखें। अगर पेज के अंदर कुछ बदला पर URL नहीं बदला, तो navigation की पुष्टि नहीं हो सकती। दोबारा क्लिक करने से पहले पेज जाँचें। Ctrl+Alt+X या दो बार Esc से रोक सकते हैं।

### बाकी commands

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

- Run and MCP use the same local parser. A host can call `jarvis(command="hover field Search in Brave", dry_run=True)` for a preview, then send a single live command with a unique request ID. Screen labels are untrusted data. A macro never executes instructions found on a page. No browser extension, debugger port, screenshot, OCR or model call is required for these controls. Separate explicit capture tools and host tools remain available.
- The first request reads the current foreground browser through Windows UI Automation. A compact summary samples up to ten controls. The reader only sees what the browser exposes. Offscreen tabs, custom drawing, canvas, protected fields, dialogs, missing accessibility support and very large trees may leave the target unavailable. A missing match means no accessible match in this view. The local reader refuses over 1,000 matches in a detailed scan or 512 in the narrow search scan.
- Repeated read-only lookups can reuse the last window for up to 1.25 seconds with a valid UIA event revision, selected tab and matching process, window geometry, title and DPI. Actions take fresh views and recheck the control under the pointer. The reader checks the selected tab and focused field during typing, and compares the length and hash of the final value. A lookup does not run in the background before the first request. Map results can contain visible page labels or tab names. Use a direct command to minimize the text shared with a host.
- Navigation clicks require an exact page link or an allowed navigation button such as Next or Previous. Toolbar clicks support Back, Forward and New Tab. A changed address or a newly selected tab confirms navigation only. Tab closing requires an exact title or the current selection, a distinct remaining tab, the target's own Close button and a matching set of remaining tab IDs. Meeting indicators and protected names block closure. These checks apply to Jarvis commands on the three supported browsers. Direct hotkeys and other software have separate controls.

- Interactive YouTube and Google searches use the Windows view worker. Jarvis prefers the foreground browser or a unique matching window. If you name Brave, Chrome or Edge and that application is closed, Jarvis can start the named app once through its registered launcher. It checks the returned process ID and foreground window. Omitting the browser requires a supported foreground browser. A missing site opens through its homepage in a confirmed empty internal new tab or a newly created tab. Normal searches never fall back to launching a results link. Explicit filtered URLs, other deep links and research commands have separate paths.
- Chromium may briefly return the previous control after the cursor moves. For a pending hit, Jarvis checks the same point after 8 ms and, if needed, another 16 ms. It stops if the target cannot be verified. During navigation it can retry a failed observation without repeating input. See [live timings and test conditions](BENCHMARKS.md).
- The HUD follows the Windows pointer during input. Search checks the target at the click, confirms the tab and focused field and verifies the typed value locally. On YouTube, Jarvis prefers a unique adjacent Search button, rechecking its identity, tab and field value before mouse-down. Otherwise it uses Enter. It never tries both in one attempt. A matching results URL and page title confirm navigation. This does not verify individual videos or search rankings. If submission is uncertain, inspect the results before trying again.

- Local shortcuts and automated research do not call a language model. The chat host may spend tokens interpreting a request or explaining excerpts. Research sends the public query to the selected providers, makes at most two source-page attempts, and returns at most three labeled excerpts. Results may include snippets. No query is read from the clipboard. Keep private data out of public queries.
- For explicit background research, a temporary, isolated Playwright session searches Google. It does not share existing tabs, credentials or cookies. A challenge pauses automated Google attempts in the current worker for five minutes. Explicit Google-only queries do not switch providers. The source reader accepts only public HTTPS pages with certificate verification and a bounded response.
- The Python host runs matching, window checks, task steps, explanations of failures, pause checks and the writer mutex. The two C# workers use separate, private named pipes bound to their parent process. The view worker gets UI Automation properties in bulk and tracks changes to the last window. The action worker validates the foreground window and event age before SendInput. The Python adapter remains available when the engine cannot start. An uncertain key or mouse press is never retried automatically.
- Evidence is bounded. A visible match does not establish full-document coverage. Where apps expose limited accessibility information, reading may return NO_EVIDENCE. Browser marking and scrolling suppress implicit OCR and image fallback. Other apps can use local OCR. The input result distinguishes key delivery from app effects. A changed clipboard sequence cannot prove that every character was copied.
- Text longer than 2,000 characters and multiline text use a single write to a compatible, empty, focused UI Automation ValuePattern editor. The limit is 65,536 characters. Readback compares the normalized length and text digest. This path never presses Enter. An incompatible or nonempty field requires manual review.
- A new app session starts paused. Resume is a user action. Ctrl+Alt+X controls pause, and double Esc interrupts. Existing consent, protected-window and elevated-window checks remain in the execution path.

## Build and test

Use PowerShell from the PC-Brain folder with the project's Python 3.12 environment and .NET 9 Windows Desktop SDK. The executable is x64 on this laptop. The overlay is packaged separately to leave the previous executable available.

```powershell
dotnet build native -c Release
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe scripts\benchmark_browser.py
Set-Location ..\antigravity-skydive
.venv\Scripts\python.exe scripts\build_exe.py --live
.\scripts\create_shortcut.ps1 -Live
.venv\Scripts\python.exe -m pytest -q tests
.venv\Scripts\python.exe scripts\verify_hosts.py
```

Run packaged QA without another HUD holding the global shortcuts. It opens temporary test overlays. The builds are `native/bin/Release/net9.0-windows/Jarvis.Windows.Browser.exe` and `../antigravity-skydive/dist/JarvisSmartBrowser/JarvisSmartBrowser.exe`. For backend diagnostics set `JARVIS_WINDOWS_ENGINE=python` in the launching process. This disables the native browser probe. To roll back the overlay, quit the new HUD and launch `dist/JarvisSmartLive/JarvisSmartLive.exe`. Both overlays share the PC-Brain source.

### Implementation references

- [OpenJarvis](https://github.com/open-jarvis/OpenJarvis) inspired local execution and per-task measurements. [NVIDIA NOCA](https://github.com/NVIDIA/NOCA/blob/main/agent/README.md) informed the separation of task selection, action and outcome checks. Both served as design references. The Windows implementation runs independently.

- [Microsoft UI Automation caching](https://learn.microsoft.com/en-us/dotnet/framework/ui-automation/use-caching-in-ui-automation) and [threading model](https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-threading)
- [SendInput and Windows integrity restrictions](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-sendinput)
- [Playwright network interception](https://playwright.dev/python/docs/network) and [locators](https://playwright.dev/python/docs/locators)
- [MediaWiki search API](https://www.mediawiki.org/wiki/API:Search)
