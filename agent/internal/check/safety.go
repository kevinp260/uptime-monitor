package check

import (
	"net"
	"net/http"
	"syscall"
)

// NewHTTPClient returns the *http.Client used for checks.
//
//   - A fresh connection per request (keep-alives off), so every response time
//     includes DNS, TCP and TLS like the built-in checker's.
//   - No per-phase time limits of its own: the monitor's timeout, enforced by Check
//     through the request context, covers connecting, the TLS handshake and reading.
//     (http.DefaultTransport would otherwise cut the TLS handshake at 10 seconds,
//     before a 15-60 second monitor timeout.)
//   - Unless opts.AllowPrivate is set, the dialer refuses to connect to addresses
//     that are not publicly routable (ErrPrivateTarget). The check runs on the
//     resolved IP right before connecting, so a hostname that resolves to 10.0.0.5 is
//     blocked too.
func NewHTTPClient(opts Options) *http.Client {
	dialer := &net.Dialer{} // no Timeout: the per-check context bounds it
	if !opts.AllowPrivate {
		dialer.Control = func(network, address string, _ syscall.RawConn) error {
			host, _, err := net.SplitHostPort(address)
			if err != nil {
				return err
			}
			if ip := net.ParseIP(host); ip == nil || IsBlockedIP(ip) {
				return ErrPrivateTarget
			}
			return nil
		}
	}
	transport := http.DefaultTransport.(*http.Transport).Clone()
	transport.DialContext = dialer.DialContext
	transport.TLSHandshakeTimeout = 0
	transport.ResponseHeaderTimeout = 0
	transport.DisableKeepAlives = true
	transport.Proxy = nil // checks go straight to the site
	return &http.Client{Transport: transport}
}

// blockedNets are special-purpose ranges that are not publicly routable, in addition
// to what net.IP's own methods cover (private, loopback, link-local, multicast,
// unspecified). The list mirrors Python's ipaddress "is_global", which the server's
// checker uses, so both locations agree on what is private.
var blockedNets = mustParseCIDRs(
	"0.0.0.0/8",       // "this network"
	"100.64.0.0/10",   // shared address space: carrier-grade NAT, Tailscale, some cloud metadata (100.100.100.200)
	"192.0.0.0/24",    // IETF protocol assignments
	"192.0.2.0/24",    // documentation
	"198.18.0.0/15",   // benchmarking
	"198.51.100.0/24", // documentation
	"203.0.113.0/24",  // documentation
	"240.0.0.0/4",     // reserved, includes 255.255.255.255
	"64:ff9b:1::/48",  // local-use IPv4/IPv6 translation
	"100::/64",        // discard-only
	"2001::/23",       // IETF protocol assignments
	"2001:db8::/32",   // documentation
)

// IsBlockedIP reports whether ip is an address checks must not reach by default.
func IsBlockedIP(ip net.IP) bool {
	if v4 := ip.To4(); v4 != nil {
		ip = v4 // judge IPv4-mapped IPv6 (::ffff:10.0.0.1) as the IPv4 address it is
	}
	if ip.IsPrivate() || ip.IsLoopback() || ip.IsLinkLocalUnicast() || ip.IsLinkLocalMulticast() ||
		ip.IsInterfaceLocalMulticast() || ip.IsMulticast() || ip.IsUnspecified() {
		return true
	}
	for _, n := range blockedNets {
		if n.Contains(ip) {
			return true
		}
	}
	return false
}

func mustParseCIDRs(cidrs ...string) []*net.IPNet {
	nets := make([]*net.IPNet, len(cidrs))
	for i, c := range cidrs {
		_, n, err := net.ParseCIDR(c)
		if err != nil {
			panic(err)
		}
		nets[i] = n
	}
	return nets
}
