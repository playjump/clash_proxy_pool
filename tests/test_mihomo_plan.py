from clash_proxy_pool.fetcher import FetchedNode
from clash_proxy_pool.mihomo import build_mihomo_plan, unique_node_name

NODE_A = {"name": "Japan,Tokyo 1", "type": "ss", "server": "1.1.1.1", "port": 8388}
NODE_B = {"name": "US-1", "type": "ss", "server": "2.2.2.2", "port": 8388}
NODE_C = {"name": "HK-1", "type": "ss", "server": "3.3.3.3", "port": 8388}


def subs(nodes):
    return [[FetchedNode(name=n["name"], raw=n) for n in nodes]]


def test_plan_takes_first_max_ips_in_order():
    plan = build_mihomo_plan(subs([NODE_A, NODE_B, NODE_C]), "127.0.0.1", 7891, max_ips=2)
    assert [p.name for p in plan.proxies] == ["Japan,Tokyo 1", "US-1"]
    assert [p.proxy_id for p in plan.proxies] == ["0-Japan_Tokyo_1", "0-US-1"]
    assert plan.ports == [7891, 7892]
    assert plan.host == "127.0.0.1"


def test_plan_proxy_info_fields():
    plan = build_mihomo_plan(subs([NODE_A]), "127.0.0.1", 7891, max_ips=10)
    p = plan.proxies[0]
    assert p.address == "127.0.0.1:7891"
    assert p.url == "http://127.0.0.1:7891"
    assert p.real_ip is None
    assert p.status == "available"


def test_plan_config_shape():
    plan = build_mihomo_plan(subs([NODE_A, NODE_B]), "127.0.0.1", 7891, max_ips=10)
    cfg = plan.config
    assert cfg["mode"] == "rule"
    assert cfg["log-level"] == "warning"
    assert cfg["allow-lan"] is False
    # mihomo 的真实 schema：listeners 按 name 索引，每个 listener 用 proxy 字段
    # 直连固定节点（SpecialProxy）；不存在 "inbound" 键，也没有 INBOUND-PORT 规则。
    assert "inbound" not in cfg
    assert cfg["listeners"] == [
        {
            "name": "0-Japan_Tokyo_1",
            "type": "mixed",
            "port": 7891,
            "listen": "127.0.0.1",
            "proxy": "0-Japan_Tokyo_1",
        },
        {
            "name": "0-US-1",
            "type": "mixed",
            "port": 7892,
            "listen": "127.0.0.1",
            "proxy": "0-US-1",
        },
    ]
    assert cfg["proxies"][0]["name"] == "0-Japan_Tokyo_1"
    assert cfg["proxies"][0]["server"] == "1.1.1.1"  # 原始字段透传
    assert cfg["rules"] == ["MATCH,DIRECT"]


def test_plan_dedup_names_across_subscriptions():
    two_subs = subs([NODE_B]) + subs([NODE_B])  # 两个订阅都有 "US-1"
    plan = build_mihomo_plan(two_subs, "127.0.0.1", 7891, max_ips=10)
    assert [p.proxy_id for p in plan.proxies] == ["0-US-1", "1-US-1"]


def test_plan_empty_selection():
    plan = build_mihomo_plan(subs([NODE_A]), "127.0.0.1", 7891, max_ips=0)
    assert plan.proxies == []
    assert plan.config["listeners"] == []
    assert plan.config["rules"] == ["MATCH,DIRECT"]


def test_unique_node_name_sanitizes_and_dedups():
    used: set[str] = set()
    assert unique_node_name(0, "Japan,Tokyo 1", used) == "0-Japan_Tokyo_1"
    assert unique_node_name(0, "Japan,Tokyo 1", used) == "0-Japan_Tokyo_1-2"
