"""Configuration keys and defaults for LAN Phone Presence."""

DOMAIN = "lan_phone_presence"

CONF_EXPECTED_MAC = "expected_mac"
CONF_ICMP = "icmp_enabled"
CONF_UDP = "udp_enabled"
CONF_DIRECT_ARP = "direct_arp_enabled"
CONF_UDP_PORT = "udp_port"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_HOME_SCAN_INTERVAL = "home_scan_interval"
CONF_ARRIVAL_RECHECK_INTERVAL = "arrival_recheck_interval"
CONF_HOME_HITS = "home_hits"
CONF_HOME_WINDOW = "home_window"
CONF_AWAY_WINDOW = "away_window"
CONF_UDP_INTERVAL = "udp_interval"
CONF_ARP_WAIT = "arp_wait"

DEFAULT_PROBE_OPTIONS = {
    CONF_ICMP: True,
    CONF_UDP: True,
    CONF_DIRECT_ARP: True,
    CONF_UDP_PORT: 5353,
    CONF_UDP_INTERVAL: 15,
    CONF_ARP_WAIT: 1.0,
}

DEFAULT_POLLING_OPTIONS = {
    CONF_SCAN_INTERVAL: 5,
    CONF_HOME_SCAN_INTERVAL: 20,
    CONF_ARRIVAL_RECHECK_INTERVAL: 3,
    CONF_HOME_HITS: 2,
    CONF_HOME_WINDOW: 30,
    CONF_AWAY_WINDOW: 90,
}

MIN_HOME_SAMPLE_INTERVAL = 5
DIRECT_ARP_INTERVAL = 30
UDP_PAYLOAD = b"ping"

ATTR_CONFIRMED_STATE = "last_confirmed_state"
ATTR_CONFIRMED_AT = "last_confirmed_at"
ATTR_CONFIRMATION_EVIDENCE = "last_confirmation_evidence"
ATTR_PENDING_REASON = "pending_reason"
