// Command uptime-agent checks your monitors from another location and reports the
// results to your Uptime Monitor server.
//
//	UPTIME_SERVER_URL=https://monitor-host.your-tailnet.ts.net \
//	UPTIME_AGENT_TOKEN=uma_... \
//	uptime-agent
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"sync/atomic"
	"syscall"
	"time"

	"github.com/kevinp260/uptime-monitor/agent/internal/api"
	"github.com/kevinp260/uptime-monitor/agent/internal/check"
	"github.com/kevinp260/uptime-monitor/agent/internal/config"
	"github.com/kevinp260/uptime-monitor/agent/internal/scheduler"
	"github.com/kevinp260/uptime-monitor/agent/internal/version"
)

// checker holds the current check options and the HTTP client built from them, so
// a config change can swap both at once while checks are running.
type checker struct {
	opts   check.Options
	client *http.Client
}

func main() {
	showVersion := flag.Bool("version", false, "print the version and exit")
	flag.Parse()
	if *showVersion {
		fmt.Println(version.UserAgent())
		return
	}
	logger := slog.New(slog.NewTextHandler(os.Stderr, nil))
	if err := run(logger); err != nil {
		logger.Error("agent stopped", "error", err)
		os.Exit(1)
	}
}

func run(logger *slog.Logger) error {
	cfg, err := config.Load(os.Getenv)
	if err != nil {
		return err
	}
	// Ctrl-C or `systemctl stop` cancels ctx; everything below shuts down from that.
	sigCtx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	// A rejected token (agent disabled or token replaced on the Agents page) also
	// stops the agent, with the reason, instead of retrying forever.
	ctx, abort := context.WithCancelCause(sigCtx)
	defer abort(nil)
	stopIfUnauthorized := func(err error) {
		if errors.Is(err, api.ErrUnauthorized) {
			abort(err)
		}
	}

	client := api.NewClient(cfg.ServerURL, cfg.Token, version.UserAgent(), &http.Client{Timeout: 30 * time.Second})
	logger.Info("starting", "version", version.Version, "server", cfg.ServerURL, "concurrency", cfg.Concurrency)

	serverCfg, etag, err := fetchUntilReady(ctx, client, logger)
	if err != nil {
		return err
	}

	var current atomic.Pointer[checker]
	apply := func(c api.Config) {
		opts := check.OptionsFromConfig(c)
		current.Store(&checker{opts: opts, client: check.NewHTTPClient(opts)})
	}
	apply(serverCfg)

	runner := &scheduler.Runner{
		Concurrency: cfg.Concurrency,
		SubmitEvery: time.Duration(serverCfg.SubmitIntervalSeconds) * time.Second,
		BatchSize:   serverCfg.MaxBatchSize,
		Logger:      logger,
		Check: func(ctx context.Context, m api.Monitor) api.Result {
			c := current.Load()
			return check.Check(ctx, c.client, m, c.opts)
		},
		Submit: func(ctx context.Context, results []api.Result) error {
			resp, err := client.SubmitResults(ctx, results)
			if err != nil {
				stopIfUnauthorized(err)
				return err
			}
			for _, r := range resp.Rejected {
				logger.Warn("server rejected a result", "index", r.Index, "error", r.Error)
			}
			logger.Debug("submitted", "accepted", resp.Accepted, "duplicates", resp.Duplicates)
			return nil
		},
	}
	runner.SetMonitors(serverCfg.Monitors)
	logger.Info("connected", "agent", serverCfg.Agent.Name, "monitors", len(serverCfg.Monitors))

	go pollConfig(ctx, client, etag, time.Duration(serverCfg.PollIntervalSeconds)*time.Second, logger, stopIfUnauthorized, func(c api.Config) {
		apply(c)
		runner.SetMonitors(c.Monitors)
		logger.Info("config updated", "monitors", len(c.Monitors))
	})

	if err := runner.Run(ctx); err != nil {
		return err
	}
	if cause := context.Cause(ctx); errors.Is(cause, api.ErrUnauthorized) {
		return cause
	}
	logger.Info("stopped")
	return nil
}

// fetchUntilReady gets the first config, retrying with growing pauses while the
// server is unreachable. A rejected token is fatal: retrying cannot fix it.
func fetchUntilReady(ctx context.Context, client *api.Client, logger *slog.Logger) (api.Config, string, error) {
	wait := 2 * time.Second
	for {
		cfg, etag, _, err := client.FetchConfig(ctx, "")
		if err == nil {
			return cfg, etag, nil
		}
		if errors.Is(err, api.ErrUnauthorized) {
			return api.Config{}, "", err
		}
		logger.Warn("cannot reach the server yet", "error", err, "retry_in", wait)
		select {
		case <-ctx.Done():
			return api.Config{}, "", ctx.Err()
		case <-time.After(wait):
		}
		wait = min(wait*2, time.Minute)
	}
}

// pollConfig asks for the config every interval and calls onChange when it changed.
func pollConfig(ctx context.Context, client *api.Client, etag string, every time.Duration, logger *slog.Logger, onError func(error), onChange func(api.Config)) {
	if every <= 0 {
		every = time.Minute
	}
	ticker := time.NewTicker(every)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
		cfg, newETag, notModified, err := client.FetchConfig(ctx, etag)
		switch {
		case err != nil:
			onError(err)
			if ctx.Err() == nil {
				logger.Warn("config refresh failed; keeping the current monitors", "error", err)
			}
		case !notModified:
			etag = newETag
			onChange(cfg)
		}
	}
}
