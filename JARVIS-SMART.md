# Jarvis Smart for Windows

PC-Brain 0.4.0 works with the Jarvis Smart 0.5.0 overlay. The two projects stay next to each other. The desktop executable uses the PC-Brain Python environment, so keep both folders in place.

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
| `google Windows UI Automation` | आपके browser में Google search खोलेगा। |
| `google Windows UI Automation and explain` | केवल Google के results और उनसे मिले public sources से अंश लाएगा। |
| `research Windows UI Automation` | Google से शुरू करेगा। ज़रूरत पर Microsoft Learn और Wikipedia आज़माएगा। |

Run स्थानीय नियम और चुने हुए वाक्यांश इस्तेमाल करता है। पूरी तरह खुली बातचीत के लिए Codex या Antigravity में Jarvis tool इस्तेमाल करें। जवाब में छोटा सार और links माँगें। नया server लोड करने के लिए पहले से खुले host को MCP reconnect या restart करना पड़ सकता है।

## Design and limits

- Local shortcuts and automated research do not call a language model. The chat host may spend tokens interpreting a request or explaining excerpts. Research sends the public query to the selected providers, makes at most two source-page attempts, and returns at most three labeled excerpts. Results may include snippets. No query is read from the clipboard. Keep private data out of public queries.
- A temporary, isolated Playwright session searches Google. It does not share existing tabs, credentials or cookies. A challenge pauses automated Google attempts in the current worker for five minutes. Explicit Google-only queries do not switch providers. An ordinary Google launch remains available for manual browsing. The source reader accepts only public HTTPS pages with certificate verification and a bounded response.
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
.venv\Scripts\python.exe scripts\build_exe.py --smart
.venv\Scripts\python.exe -m pytest -q tests
.venv\Scripts\python.exe scripts\verify_hosts.py
```

Run packaged QA without another HUD holding the global shortcuts. It opens temporary test overlays. The two build folders are `native/bin/Release/net9.0-windows` and `../antigravity-skydive/dist/JarvisSmart`. To use the original Python backend for diagnostics set `JARVIS_WINDOWS_ENGINE=python` in the launching process. To roll back the overlay, quit the new HUD and launch `dist/AntigravitySkydive/AntigravitySkydive.exe`.

### Implementation references

- [Microsoft UI Automation caching](https://learn.microsoft.com/en-us/dotnet/framework/ui-automation/use-caching-in-ui-automation) and [threading model](https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-threading)
- [SendInput and Windows integrity restrictions](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-sendinput)
- [Playwright network interception](https://playwright.dev/python/docs/network) and [locators](https://playwright.dev/python/docs/locators)
- [MediaWiki search API](https://www.mediawiki.org/wiki/API:Search)
