// Package version holds the agent's version, sent to the server in the User-Agent.
package version

// Version is bumped by hand when the agent changes behaviour.
const Version = "1.0.2"

// UserAgent identifies this program to the Uptime Monitor server.
// (Monitored sites see the user_agent string from the server's config instead.)
func UserAgent() string {
	return "uptime-agent/" + Version
}
