"""Shared validation for the Windows USB installer."""
from ipaddress import IPv4Address, IPv4Network


LAN_NETWORKS = tuple(IPv4Network(value) for value in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def lan_host(value):
    require(isinstance(value, str), '请输入原厂路由器的 LAN IPv4 地址。')
    try:
        address = IPv4Address(value)
    except ValueError:
        raise ValueError('请输入原厂路由器的 LAN IPv4 地址。') from None
    require(any(address in network for network in LAN_NETWORKS) and address.packed[-1] not in (0, 255),
            '请输入有效的私有 LAN IPv4 地址。')
    return str(address)
