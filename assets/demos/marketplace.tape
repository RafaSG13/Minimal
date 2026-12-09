Output marketplace.gif
Source common.tape

Type "minimal"
Enter
Wait+Screen@30s /claude-sonnet-5-5/
Sleep 2s

# Install a theme.
Type "/ext"
Sleep 300ms
Enter
Wait+Screen@30s /enter selects/
Sleep 1.5s
Enter
Wait+Screen@60s /Category/
Sleep 1.5s
Down
Sleep 700ms
Enter
Wait+Screen@30s /Themes ·/
Sleep 1.5s
Down@250ms 6
Sleep 700ms
Space
Sleep 1s
Enter
Wait+Screen@30s /Install 1 item/
Sleep 1.5s
Enter
Wait+Screen@30s /Static scan/
Sleep 2.5s
Enter
Sleep 3s
Type "/theme cyberpunk"
Sleep 300ms
Enter
Sleep 2.5s

# Install four widgets.
Type "/ext"
Sleep 300ms
Enter
Wait+Screen@30s /enter selects/
Sleep 1.5s
Enter
Wait+Screen@60s /Category/
Sleep 1.5s
Down@250ms 3
Sleep 700ms
Enter
Wait+Screen@30s /TUI components ·/
Sleep 1.5s
Down@250ms 2
Space
Down@250ms 7
Space
Down@250ms 4
Space
Down@250ms 4
Space
Sleep 1s
Enter
Wait+Screen@30s /Install 4 item/
Sleep 1.5s
Enter
Wait+Screen@30s /Static scan/
Sleep 2.5s
Enter
Sleep 5s
Type "/new"
Sleep 300ms
Enter
Sleep 2.5s
Type "What can you do?"
Enter
Wait+Screen@30s /comes from extensions/
Sleep 4s
