// 把某个 UTI 的默认打开程序设为指定 app bundle id。
// 用法: swift set_default.swift <uti> <bundle-id>
// .eww 的动态 UTI 可用 `mdls -raw -name kMDItemContentType some.eww` 取。
import Foundation
import CoreServices

let args = CommandLine.arguments
guard args.count >= 3 else {
    print("usage: set_default <uti> <bundle-id>")
    exit(2)
}
let status = LSSetDefaultRoleHandlerForContentType(
    args[1] as CFString, LSRolesMask.all, args[2] as CFString)
print(status == noErr ? "ok" : "failed status=\(status)")
exit(status == noErr ? 0 : 1)
