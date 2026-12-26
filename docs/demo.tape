# Recorded with: vhs docs/demo.tape (after one uncached build of the same URL)
Output docs/demo.gif
Set Shell bash
Set FontSize 15
Set Width 1120
Set Height 520
Set Padding 18
Set Theme "GitHub Dark"
Set TypingSpeed 25ms
Hide
Type "export PS1='$ ' PATH=$PWD/.venv/bin:$PATH && clear"
Enter
Show
Type "d2c build https://raw.githubusercontent.com/HackerNews/API/HEAD/README.md --name hn"
Enter
Wait+Screen@120s /spent now/
Sleep 1s
Type "grep -A4 '^ENDPOINTS' connectors/hn/connector.py"
Enter
Sleep 4s
