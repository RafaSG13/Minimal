Output before_after.gif
Source common.tape

Type "minimal"
Enter
Wait+Screen@30s /claude-sonnet-5-5/
Sleep 2s
Type "What can you do?"
Enter
Wait+Screen@30s /comes from extensions/
Sleep 3s
Ctrl+Q
Sleep 1s
Type "cp -R ~/minimal-look/. ~/.minimal/   # themes, a logo and panels"
Enter
Sleep 1.5s
Type "minimal -c"
Enter
Wait+Screen@30s /claude-sonnet-5-5/
Sleep 3s
Type "Plan the next steps for acme."
Enter
Wait+Screen@30s /tick steps off/
Sleep 5s
