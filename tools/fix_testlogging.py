import io

content = '''// Package testlogging 提供测试进程内的日志展示收敛，避免 CI 单 job 输出超过 4MB。
package testlogging

import (
	"context"
	"strings"
	"unicode/utf8"

	"github.com/gogf/gf/v2/os/glog"
)

// EntryLimit 是单条测试日志的最大展示长度（仅截断展示，不影响断言与业务结果）。
const EntryLimit = 8 * 1024

// truncationMarker 标明该条目只保留了前 EntryLimit 字节。
const truncationMarker = "...[test log entry truncated]"

// InstallTruncation 在测试进程内截断超长日志条目。
// 大字段、批量 SQL、加密指纹等 DEBUG 日志只保留前 EntryLimit 字节。
func InstallTruncation() {
	glog.SetDefaultHandler(truncateHandler)
}

// InstallTruncationOn 把截断 handler 安装到指定 logger（用于测试验证）。
func InstallTruncationOn(logger *glog.Logger) {
	logger.SetHandlers(truncateHandler)
}

func truncateHandler(ctx context.Context, in *glog.HandlerInput) {
	// 默认 handler 执行前 Buffer 可能尚未写入格式化内容，
	// 必须从 HandlerInput.String() 取待输出文本后再截断。
	if text := in.String(); len(text) > EntryLimit {
		in.Buffer.Reset()
		in.Buffer.WriteString(TruncateText(text, EntryLimit))
	}
	in.Next(ctx)
}

// TruncateText 截取前 limit 字节，并保证结果以换行结束：
// 这样紧随其后的测试框架输出（--- PASS/FAIL）不会被并入同一行，
// test2json 仍能解析出用例事件。截断点回退到 UTF-8 字符边界，
// 不会把多字节字符切成半个。
func TruncateText(text string, limit int) string {
	if limit > len(text) {
		limit = len(text)
	}
	for limit > 0 && limit < len(text) && !utf8.RuneStart(text[limit]) {
		limit--
	}
	var b strings.Builder
	b.Grow(limit + len(truncationMarker) + 2)
	b.WriteString(text[:limit])
	b.WriteString("\\n")
	b.WriteString(truncationMarker)
	b.WriteString("\\n")
	return b.String()
}
'''

path = r'D:\backend\backend\.agents\worktrees\3982-cert-history-ship\internal\testlogging\testlogging.go'
with io.open(path, 'w', encoding='utf-8', newline='\n') as f:
    f.write(content)
print('written', len(content))
with io.open(path, encoding='utf-8') as f:
    print(f.read()[:160])
