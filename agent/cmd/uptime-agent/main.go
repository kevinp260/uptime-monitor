// Command uptime-agent checks your monitors from another location and reports the
// results to your Uptime Monitor server.
//
//	UPTIME_SERVER_URL=https://monitor-host.your-tailnet.ts.net \
//	UPTIME_AGENT_TOKEN=uma_... \
//	go run ./cmd/uptime-agent
//
// MILESTONE 7: wire the packages together. There are no unit tests for this file;
// you test it by running the agent against your server (see agent/README.md).
package main

import (
	"context"
	"errors"
	"log/slog"
	"os"
	"time"

	"github.com/kevinp260/uptime-monitor/agent/internal/api"
)

func main() {
	logger := slog.New(slog.NewTextHandler(os.Stderr, nil))
	if err := run(logger); err != nil {
		logger.Error("agent stopped", "error", err)
		os.Exit(1)
	}
}

// run starts the agent and returns when it is told to stop (Ctrl-C or SIGTERM).
//
// TODO(milestone 7), step by step:
//
//  1. cfg, err := config.Load(os.Getenv)
//  2. ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
//     and defer stop(). Cancelling ctx is how every part learns to shut down.
//  3. client := api.NewClient(cfg.ServerURL, cfg.Token, version.UserAgent(),
//     &http.Client{Timeout: 30 * time.Second})
//  4. serverCfg, etag, err := fetchUntilReady(ctx, client, logger)
//  5. Build the check options and HTTP client from serverCfg:
//     opts := check.OptionsFromConfig(serverCfg); httpClient := check.NewHTTPClient(opts)
//     (Stretch: keep both in an atomic.Pointer so a config change can replace them
//     while checks are running.)
//  6. Create a scheduler.Runner with Concurrency, SubmitEvery, BatchSize from the
//     configs, a Logger, and two functions:
//     Check:  func(ctx context.Context, m api.Monitor) api.Result { return check.Check(ctx, httpClient, m, opts) }
//     Submit: call client.SubmitResults, log every resp.Rejected entry, return the error.
//  7. runner.SetMonitors(serverCfg.Monitors), and log that you are connected.
//  8. go pollConfig(ctx, client, etag, poll interval, logger, onChange) where onChange
//     calls runner.SetMonitors with the new monitors.
//  9. return runner.Run(ctx)
func run(logger *slog.Logger) error {
	return errors.New("the agent is not wired up yet (milestone 7)")
}

// fetchUntilReady gets the first config, retrying while the server is unreachable:
// wait 2s, then 4s, 8s ... up to 1 minute between tries (time.After in a select with
// ctx.Done(), so Ctrl-C still works while waiting). Log each failure.
//
// errors.Is(err, api.ErrUnauthorized) is fatal: return it, retrying cannot help.
func fetchUntilReady(ctx context.Context, client *api.Client, logger *slog.Logger) (api.Config, string, error) {
	// TODO(milestone 7)
	return api.Config{}, "", errors.New("fetchUntilReady is not implemented yet")
}

// pollConfig asks for the config every `every` (a time.Ticker) until ctx is done,
// passing the last ETag. When the server returns a new config, remember its ETag and
// call onChange. On an error, log it and keep the current monitors.
func pollConfig(ctx context.Context, client *api.Client, etag string, every time.Duration, logger *slog.Logger, onChange func(api.Config)) {
	// TODO(milestone 7)
}
