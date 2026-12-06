#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TurBoTse/padavan：LED 修复 + 插件中心接入。

用法：在 /opt/rt-n56u 根目录执行（overlay 已解压到当前树）
  python3 pc_turbo_patch.py
"""
import os, re, sys

def read(p):
    with open(p, encoding="utf-8", errors="surrogateescape") as f:
        return f.read()

def write(p, s):
    with open(p, "w", encoding="utf-8", errors="surrogateescape", newline="\n") as f:
        f.write(s)

def sub1(path, pattern, repl, count=1, regex=False, label="", optional=False):
    s = read(path)
    if regex:
        n = len(re.findall(pattern, s, re.M))
        if n != count:
            if optional:
                print(f"SKIP {label or path}: regex 命中 {n} 次(期望 {count})")
                return False
            raise SystemExit(f"FAIL [{label or path}] regex 命中 {n} 次(期望 {count}): {pattern!r}")
        s2 = re.sub(pattern, repl, s, count=count, flags=re.M)
    else:
        n = s.count(pattern)
        if n != count:
            if optional:
                print(f"SKIP {label or path}: 锚点命中 {n} 次(期望 {count})")
                return False
            raise SystemExit(f"FAIL [{label or path}] 锚点命中 {n} 次(期望 {count}): {pattern!r}")
        s2 = s.replace(pattern, repl, count)
    write(path, s2)
    print(f"OK  {label or path}")
    return True

# =====================================================================
# 一、LED 修复（B70：GPIO6 白灯=真实状态/WAN 灯，GPIO7 红灯=电源灯）
# =====================================================================
DTS = "trunk/linux-4.4.x/arch/mips/boot/dts/ralink/b70.dts"
sub1(DTS, r'label = "power";(\s*)gpios = <&gpio0 6 GPIO_ACTIVE_LOW>;',
     r'label = "wan";\1gpios = <&gpio0 6 GPIO_ACTIVE_LOW>;', regex=True,
     label="led: 白灯(gpio6) -> wan")
sub1(DTS, r'label = "wan";(\s*)gpios = <&gpio0 7 GPIO_ACTIVE_HIGH>;',
     r'label = "power";\1gpios = <&gpio0 7 GPIO_ACTIVE_LOW>;', regex=True,
     label="led: 红灯(gpio7) -> power")
sub1(DTS, r'\n[ \t]*linux,default-trigger = "heartbeat";', '', regex=True,
     label="led: 去掉白灯 heartbeat 触发")

DEF = "trunk/user/shared/src/defaults.c"
sub1(DEF, '\t{ "front_led_pwr", "1" },', '\t{ "front_led_pwr", "0" },',
     label="led: 红灯(power) 默认熄灭")

# 联网检测默认地址：原版全是海外 DNS/TCP53，国内网络容易恒失败，红/白灯状态就一直是错的
sub1(DEF, '\t{ "di_poll_mode", "0" },', '\t{ "di_poll_mode", "1" },', optional=True, label="led: di_poll_mode")
sub1(DEF, '\t{ "di_addr0", "114.114.114.114" },', '\t{ "di_addr0", "223.5.5.5" },', optional=True, label="led: di_addr0")
sub1(DEF, '\t{ "di_port0", "53" },', '\t{ "di_port0", "443" },', optional=True, label="led: di_port0")
sub1(DEF, '\t{ "di_addr1", "208.67.222.222" },', '\t{ "di_addr1", "223.6.6.6" },', optional=True, label="led: di_addr1")
sub1(DEF, '\t{ "di_port1", "53" },', '\t{ "di_port1", "443" },', optional=True, label="led: di_port1")

# =====================================================================
# 二、插件中心：httpd 路由
# =====================================================================
HTTPD = "trunk/user/httpd/src/httpd.c"
sub1(HTTPD,
     "\tint len, login_state, method_id, do_logout, clen = 0;",
     "\tint len, login_state, method_id, do_logout, clen = 0;\n\tint is_plugin_file = 0;",
     label="httpd: is_plugin_file 声明")

PLUGIN_FN = r'''
/* ------------------------------------------------------------------------
 * plugincenter: 插件 Web 页面映射
 *   /plugin/<pkg>/<file>  ->  /etc/storage/plugins/<pkg>/web/<file>
 * ------------------------------------------------------------------------ */
#define PLUGIN_URL_PREFIX	"plugin/"
#define PLUGIN_STORE_DIR	"/etc/storage/plugins"
#define PLUGIN_WEB_SUBDIR	"web"
#define PLUGIN_PKG_NAME_MAX	64
#define PLUGIN_PATH_MAX		512

static char *
plugin_web_path(const char *url)
{
	static char path[PLUGIN_PATH_MAX];
	const char *pkg, *pkg_end, *rest, *s;
	char *d;
	int all_dot;

	if (strncmp(url, PLUGIN_URL_PREFIX, sizeof(PLUGIN_URL_PREFIX) - 1) != 0)
		return NULL;

	pkg = url + sizeof(PLUGIN_URL_PREFIX) - 1;
	pkg_end = strchr(pkg, '/');
	if (!pkg_end || pkg_end == pkg || *(pkg_end + 1) == '\0')
		return NULL;
	if ((size_t) (pkg_end - pkg) > PLUGIN_PKG_NAME_MAX)
		return NULL;

	all_dot = 1;
	for (s = pkg; s < pkg_end; s++) {
		unsigned char c = (unsigned char) *s;

		if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') ||
		      (c >= 'A' && c <= 'Z') || c == '_' || c == '-' || c == '.'))
			return NULL;
		if (c != '.')
			all_dot = 0;
	}
	if (all_dot)
		return NULL;

	rest = pkg_end + 1;
	for (s = rest; ; s++) {
		if (*s == '\\')
			return NULL;
		if (s[0] == '.' && s[1] == '.' &&
		    (s == rest || s[-1] == '/') && (s[2] == '/' || s[2] == '\0'))
			return NULL;
		if (*s == '\0')
			break;
	}

	if (strlen(PLUGIN_STORE_DIR) + (size_t) (pkg_end - pkg) +
	    sizeof(PLUGIN_WEB_SUBDIR) + strlen(rest) + 4 > sizeof(path))
		return NULL;

	d = path;
	strcpy(d, PLUGIN_STORE_DIR);
	d += strlen(PLUGIN_STORE_DIR);
	*d++ = '/';
	memcpy(d, pkg, (size_t) (pkg_end - pkg));
	d += (pkg_end - pkg);
	*d++ = '/';
	memcpy(d, PLUGIN_WEB_SUBDIR, sizeof(PLUGIN_WEB_SUBDIR) - 1);
	d += sizeof(PLUGIN_WEB_SUBDIR) - 1;
	*d++ = '/';
	strcpy(d, rest);

	return path;
}

static void
handle_request(FILE *conn_fp, const conn_item_t *item)'''
sub1(HTTPD, "\nstatic void\nhandle_request(FILE *conn_fp, const conn_item_t *item)",
     "\n" + PLUGIN_FN, label="httpd: plugin_web_path 函数")

sub1(HTTPD,
     "\tquery = file;\n\tstrsep(&query, \"?\");\n",
     "\tquery = file;\n\tstrsep(&query, \"?\");\n\n"
     "\t/* plugincenter: 插件自带页面走 /plugin/<pkg>/<file> */\n"
     "\t{\n"
     "\t\tchar *plugin_path = plugin_web_path(file);\n"
     "\t\tif (plugin_path != NULL) {\n"
     "\t\t\tfile = plugin_path;\n"
     "\t\t\tis_plugin_file = 1;\n"
     "\t\t}\n"
     "\t}\n",
     label="httpd: 插件页面路由")

sub1(HTTPD,
     "\tif (!handler->pattern) {\n"
     "\t\tsend_error( 404, \"Not Found\", NULL, \"URL was not found.\", conn_fp );\n"
     "\t\treturn;\n"
     "\t}\n",
     "\tif (!handler->pattern) {\n"
     "\t\tsend_error( 404, \"Not Found\", NULL, \"URL was not found.\", conn_fp );\n"
     "\t\treturn;\n"
     "\t}\n\n"
     "\t/* 插件页面不在只读 /www 里，do_ej 按相对路径会读不到，改为静态输出 */\n"
     "\tif (is_plugin_file && handler->output == do_ej)\n"
     "\t\thandler->output = do_file;\n",
     label="httpd: 插件页面静态输出")

# =====================================================================
# 三、web_ex.c：hook / **.js / SystemCmd
# =====================================================================
WEBEX = "trunk/user/httpd/src/web_ex.c"
PLUGIN_HOOK = r'''/* plugincenter: 把插件状态文件输出成 JS 数组，供 Advanced_plugincenter.asp 使用 */
static int ej_plugin_center_hook(int eid, webs_t wp, int argc, char **argv)
{
	const char *path = "/etc/storage/plugins/.view.txt";
	FILE *fp;
	char buf[1024];
	char *q;
	int first = 1;

	fputs("[", wp);
	fp = fopen(path, "r");
	if (fp) {
		while (fgets(buf, sizeof(buf), fp) != NULL) {
			buf[strcspn(buf, "\r\n")] = 0;
			if (!buf[0]) continue;
			if (!first) fputs(",", wp);
			fputs("\"", wp);
			for (q = buf; *q; ++q) {
				if (*q == '"' || *q == '\\') fputs("\\", wp);
				fputc(*q, wp);
			}
			fputs("\"", wp);
			first = 0;
		}
		fclose(fp);
	}
	fputs("]", wp);
	fflush(wp);
	return 0;
}

'''
sub1(WEBEX, "static int ej_dump_syslog_hook(int eid, webs_t wp, int argc, char **argv)",
     PLUGIN_HOOK + "static int ej_dump_syslog_hook(int eid, webs_t wp, int argc, char **argv)",
     label="web_ex.c: ej_plugin_center_hook")

sub1(WEBEX, '\t{ "openvpn_cli_cert_hook", openvpn_cli_cert_hook},',
     '\t{ "openvpn_cli_cert_hook", openvpn_cli_cert_hook},\n\t{ "plugin_center", ej_plugin_center_hook},',
     label="web_ex.c: hook 注册")

# 编译单元
sub1("trunk/user/httpd/src/Makefile",
     "OBJS = httpd.o ej.o cgi.o web_ex.o common.o nvram_x.o ralink.o crc32.o base64.o aspbw.o initial_web_hook.o variables.o",
     "OBJS = httpd.o ej.o cgi.o web_ex.o plugin_center.o common.o nvram_x.o ralink.o crc32.o base64.o aspbw.o initial_web_hook.o variables.o",
     label="httpd/src/Makefile: 加入 plugin_center.o")

# state.js 走 do_js
sub1(WEBEX,
     '\t{ "**.js",  "text/javascript", no_cache_IE, NULL, do_ej, 1 },',
     '\t{ "**.js",  "text/javascript", no_cache_IE, NULL, do_js, 1 },',
     label="web_ex.c: **.js -> do_js")

sub1(WEBEX,
     "static char SystemCmd[128] = {0};",
     "extern void do_js(const char *url, FILE *stream);\n"
     "extern int ej_plugin_detail_hook(int eid, webs_t wp, int argc, char **argv);\n"
     "extern int ej_plugin_webui_hook(int eid, webs_t wp, int argc, char **argv);\n\n"
     "static char SystemCmd[128] = {0};",
     label="web_ex.c: extern 声明")

sub1(WEBEX,
     '\t{ "plugin_center", ej_plugin_center_hook},',
     '\t{ "plugin_center", ej_plugin_center_hook},\n'
     '\t{ "plugin_detail", ej_plugin_detail_hook},\n'
     '\t{ "plugin_webui", ej_plugin_webui_hook},',
     label="web_ex.c: 注册 plugin_detail / plugin_webui")

sub1(WEBEX, "static char SystemCmd[128] = {0};", "static char SystemCmd[4096] = {0};",
     label="web_ex.c: SystemCmd 128 -> 4096")

sub1(WEBEX,
     "\t\t\tdoSystem(\"%s >/tmp/syscmd.log 2>&1\\n\", SystemCmd);",
     "\t\t\t{\n"
     "\t\t\t\tFILE *fcmd = fopen(\"/tmp/syscmdcmd.sh\", \"w\");\n"
     "\t\t\t\tif (fcmd) {\n"
     "\t\t\t\t\tfputs(\"#!/bin/sh\\n\", fcmd);\n"
     "\t\t\t\t\tfputs(SystemCmd, fcmd);\n"
     "\t\t\t\t\tfputs(\"\\n\", fcmd);\n"
     "\t\t\t\t\tfclose(fcmd);\n"
     "\t\t\t\t}\n"
     "\t\t\t\tdoSystem(\"sh /tmp/syscmdcmd.sh >/tmp/syscmd.log 2>&1\\n\");\n"
     "\t\t\t}",
     label="web_ex.c: SystemCmd 落盘执行（绕开 512 字节）")

# =====================================================================
# 三点五、旧固件配置迁移（只改 defaults.c 不够：已有的 nvram 键不会被覆盖）
# =====================================================================
RC = "trunk/user/rc/src/rc.c"
MIGRATE = """
\t/* owl: 一次性迁移旧固件遗留的联网检测配置（否则地球图标恒为 X、白灯不亮） */
\tif (nvram_get("owl_migrate_20261206") == NULL) {
\t\tint mi;
\t\tchar mk[16];

\t\tnvram_set("di_poll_mode", "1");
\t\tnvram_set("di_addr0", "223.5.5.5");
\t\tnvram_set("di_port0", "443");
\t\tnvram_set("di_addr1", "223.6.6.6");
\t\tnvram_set("di_port1", "443");
\t\tfor (mi = 2; mi < 6; mi++) {
\t\t\tsnprintf(mk, sizeof(mk), "di_addr%d", mi);
\t\t\tnvram_unset(mk);
\t\t\tsnprintf(mk, sizeof(mk), "di_port%d", mi);
\t\t\tnvram_unset(mk);
\t\t}
\t\tnvram_set("front_led_wan", "3");
\t\tnvram_unset("led_front_t");
\t\tnvram_set("owl_migrate_20261206", "1");
\t\tnvram_need_commit = 1;
\t}
"""
sub1(RC,
     "\tnvram_need_commit = nvram_restore_defaults();",
     "\tnvram_need_commit = nvram_restore_defaults();\n" + MIGRATE,
     label="rc.c: 旧配置一次性迁移")

# =====================================================================
# 四、中文词条
# =====================================================================
DICT = "trunk/user/www/dict/CN.dict"
s = read(DICT)
if "menu5_40=" in s:
    print("OK  CN.dict 已含 menu5_40")
else:
    write(DICT, s.rstrip("\n") + "\nmenu5_40=插件中心\n")
    print("OK  CN.dict 追加 menu5_40=插件中心")

# =====================================================================
# 五、自检
# =====================================================================
assert os.path.exists("trunk/user/httpd/src/plugin_center.c"), "plugin_center.c 未落地"
s = read("trunk/user/httpd/src/plugin_center.c")
assert "plugin_menu_emit" in s and "ej_plugin_webui_hook" in s
assert os.path.exists("trunk/user/scripts/files/usr/bin/pluginctl"), "pluginctl 未落地"
print("OK  plugin_center.c %d bytes, pluginctl 就位" % len(s))
print("ALL PATCHES APPLIED")
