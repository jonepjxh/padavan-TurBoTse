#!/bin/sh
#
# PPPoE 多拨分流脚本（补丁版）
#   1. 每次执行先清理本脚本生成的 ip rule（固定优先级 200..240），不再重复堆积
#   2. 策略路由表用 ip route replace，重拨换 IP 后不会失效
#   3. 新增 IPv6 分流（默认关闭，nvram pppoemwan_ipv6=1 开启）
#

LOCKDIR="/tmp/mwan_rule.lock"
# mkdir 是原子操作，避免旧版"-f 判断 + touch"的并发竞态（开机时会被并发调用 9 次）
tries=0
while ! mkdir ${LOCKDIR} 2>/dev/null; do
	tries=$((tries+1))
	if [ $tries -ge 20 ]; then
		# 残留锁（上次异常退出）超过 20 秒则强制释放
		rmdir ${LOCKDIR} 2>/dev/null
	fi
	[ $tries -ge 40 ] && break
	sleep 1
done

PPP_NUM="$(nvram get pppoe_num)"
[ -z "$PPP_NUM" ] && PPP_NUM=1

lanip=$(ifconfig br0 2>/dev/null | grep 'inet addr' | awk '{print $2}' | tr -d 'addr:')
[ -z "$lanip" ] && lanip="192.168.8.1"

logger -t "MWAN" "rebuild rules, dial=$PPP_NUM"

# ---------- 1. 清理旧的 ip rule（固定优先级段，幂等） ----------
# 同一优先级可能残留多条，必须删干净（ip rule del 每次只删一条）
p=199
while [ $p -le 240 ]; do
	while ip rule del prio "$p" 2>/dev/null; do :; done
	p=$((p+1))
done

# ---------- 2. 清理旧的 iptables 规则 ----------
mangle_flush() {
	iptables-save -t mangle 2>/dev/null | grep -E "$1" | sed 's/^-A/iptables -t mangle -D/' > /tmp/.mwan.flush
	while read -r line; do eval "$line" 2>/dev/null; done < /tmp/.mwan.flush
	rm -f /tmp/.mwan.flush
}
nat_flush() {
	iptables-save -t nat 2>/dev/null | grep -E "$1" | sed 's/^-A/iptables -t nat -D/' > /tmp/.mwan.flush
	while read -r line; do eval "$line" 2>/dev/null; done < /tmp/.mwan.flush
	rm -f /tmp/.mwan.flush
}
mangle_flush 'CONNMARK --set-xmark 0x1[0-9a-f]'
mangle_flush 'connmark --mark 0x1[0-9a-f].*MARK --set-xmark 0x1[0-9a-f]'
nat_flush 'FULLCONENAT'

# ---------- 3. 拨号数变少时清理多余的表 ----------
for i in $(seq 1 16); do
	if [ "$i" -gt "$PPP_NUM" ]; then
		ip route flush table 2${i}0 2>/dev/null
		ip -6 route flush table 2${i}0 2>/dev/null
	fi
done

last=1
MAIN_DEV=""
MAIN_GW=""

# ---------- 4. 按连接轮转打标（IPv4） ----------
for i in $(seq 1 $PPP_NUM); do
	count=$((i-1))
	ppp_ip=$(ifconfig ppp$count 2>/dev/null | grep 'inet addr' | cut -d: -f3 | cut -d' ' -f1)
	if echo "$ppp_ip" | grep -Eq '^[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}$'; then
		iptables -t mangle -A PREROUTING -s "$lanip"/24 -m conntrack --ctstate NEW \
			-m statistic --mode nth --every $PPP_NUM --packet "$count" -j CONNMARK --set-mark 2$i
		last=$i
	fi
done

# 443 端口强制走最后一条（可选）
if [ "$(nvram get pppoemwan_443)" != "0" ]; then
	iptables -t mangle -A PREROUTING -p tcp --dport 443 -m conntrack --ctstate NEW -j CONNMARK --set-mark 2$last
	iptables -t mangle -A PREROUTING -p udp --dport 443 -m conntrack --ctstate NEW -j CONNMARK --set-mark 2$last
fi

# 固定分流规则（可选）
rulesenable="$(nvram get pppoemwan_rules_x)"
num="$(nvram get pppoemwan_staticnum_x)"
if [ "$rulesenable" != "0" ] && [ -n "$num" ] && [ "$num" != "0" ]; then
	j=0
	while [ "$j" -lt "$num" ]; do
		ip="$(nvram get pppoemwan_ip_x$j)"
		ifc="$(nvram get pppoemwan_interface_x$j)"
		if [ -n "$ip" ] && [ -n "$ifc" ]; then
			iptables -t mangle -A PREROUTING -s "$ip"/32 -m conntrack --ctstate NEW -j CONNMARK --set-mark 2$ifc
		fi
		j=$((j+1))
	done
fi

# ---------- 5. connmark 复制到 mark + 独立路由表 + NAT ----------
for i in $(seq 1 $PPP_NUM); do
	count=$((i-1))
	ppp_ip=$(ifconfig ppp$count 2>/dev/null | grep 'inet addr' | cut -d: -f3 | cut -d' ' -f1)
	if echo "$ppp_ip" | grep -Eq '^[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}$'; then
		iptables -t mangle -A PREROUTING -i br0 -m connmark --mark 2$i -j MARK --set-mark 2$i
		iptables -t nat -A POSTROUTING -o ppp$count -s "$lanip"/24 -j FULLCONENAT
		iptables -t nat -A PREROUTING -i ppp$count -j FULLCONENAT
		ip rule del prio $((200+i)) 2>/dev/null
		ip rule add fwmark 2$i table 2${i}0 prio $((200+i))
		ip route replace default via $ppp_ip dev ppp$count table 2${i}0
		# 主路由表只保留一条单线路默认路由：multipath 默认路由会让路由器本机
		# 发起的 TCP 被分散到不同拨号线（源 IP/回程不一致）导致全部超时，
		# detect_internet 探测失败 -> 后台地球图标打 X、WAN LED 红灯。
		if [ -z "$MAIN_DEV" ]; then
			MAIN_DEV="ppp$count"
			MAIN_GW="$ppp_ip"
		fi
	fi
done

if [ -n "$MAIN_DEV" ]; then
	ip route replace default via "$MAIN_GW" dev "$MAIN_DEV" 2>/dev/null \
		|| ip route replace default dev "$MAIN_DEV" 2>/dev/null
fi
ip route flush cache

# ---------- 6. IPv6 分流（默认关闭） ----------
if [ "$(nvram get pppoemwan_ipv6)" = "1" ]; then
	ok=1
	for i in $(seq 1 $PPP_NUM); do
		count=$((i-1))
		ifconfig ppp$count 2>/dev/null | grep 'inet6 addr:' | grep -v 'fe80' | grep -q 'Scope:Global' || ok=0
	done
	if [ "$ok" = "1" ]; then
		p=199
			while [ $p -le 240 ]; do
				while ip -6 rule del prio "$p" 2>/dev/null; do :; done
				p=$((p+1))
			done
		ip6tables-save -t mangle 2>/dev/null | grep -E 'CONNMARK --set-xmark 0x1[0-9a-f]' | sed 's/^-A/ip6tables -t mangle -D/' > /tmp/.mwan.flush
		while read -r line; do eval "$line" 2>/dev/null; done < /tmp/.mwan.flush
		ip6tables-save -t mangle 2>/dev/null | grep -E 'connmark --mark 0x1[0-9a-f].*MARK --set-xmark 0x1[0-9a-f]' | sed 's/^-A/ip6tables -t mangle -D/' > /tmp/.mwan.flush
		while read -r line; do eval "$line" 2>/dev/null; done < /tmp/.mwan.flush
		rm -f /tmp/.mwan.flush
		for i in $(seq 1 $PPP_NUM); do
			count=$((i-1))
			ip6tables -t mangle -A PREROUTING -i br0 -m conntrack --ctstate NEW \
				-m statistic --mode nth --every $PPP_NUM --packet "$count" -j CONNMARK --set-mark 2$i
			ip6tables -t mangle -A PREROUTING -i br0 -m connmark --mark 2$i -j MARK --set-mark 2$i
			ip -6 rule del prio $((200+i)) 2>/dev/null
			ip -6 rule add fwmark 2$i table 2${i}0 prio $((200+i))
			ip -6 route replace default dev ppp$count table 2${i}0
		done
		ip -6 route flush cache 2>/dev/null
		logger -t "MWAN" "IPv6 dispatch enabled"
	fi
fi

rmdir ${LOCKDIR} 2>/dev/null
