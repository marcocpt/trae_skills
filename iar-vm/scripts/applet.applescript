on open theFiles
	set homeDir to POSIX path of (path to home folder)
	set scriptPath to homeDir & ".iar-vm/launch.sh"
	repeat with f in theFiles
		set p to POSIX path of f
		try
			do shell script quoted form of scriptPath & " " & quoted form of p & " >/dev/null 2>&1 &"
		end try
	end repeat
end open

on run
	display dialog "把 .eww 文件拖到这个程序上；或在 Finder 里用「显示简介 → 打开方式」选它并点「全部更改」，之后双击 .eww 就会由虚拟机里的 IAR 以盘符路径打开。" buttons {"好"} default button 1 with icon note
end run
