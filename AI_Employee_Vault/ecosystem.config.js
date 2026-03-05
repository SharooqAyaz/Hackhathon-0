/**
 * PM2 Ecosystem Configuration — Platinum-Tier AI Employee
 *
 * Deploy on the cloud VM:
 *   pm2 start ecosystem.config.js
 *   pm2 save
 *   pm2 startup      (generates the systemd unit for auto-start on reboot)
 *
 * Common commands:
 *   pm2 status                  — list all processes
 *   pm2 logs orchestrator       — tail orchestrator output
 *   pm2 restart orchestrator    — manual restart
 *   pm2 monit                   — real-time CPU/memory dashboard
 *   pm2 reload ecosystem.config.js --update-env   — hot reload after config change
 */

module.exports = {
  apps: [
    // ── Main orchestrator ────────────────────────────────────────────────────
    {
      name: "orchestrator",
      script: "orchestrator.py",
      interpreter: "python3",
      cwd: __dirname,

      // Restart automatically on crash; cap to avoid restart storm
      autorestart: true,
      max_restarts: 10,
      restart_delay: 5000,         // 5 s between restarts
      min_uptime: "30s",           // must stay up 30 s to count as successful start

      // Log files (PM2 manages rotation via pm2-logrotate module)
      out_file: "Logs/pm2_orchestrator_out.log",
      error_file: "Logs/pm2_orchestrator_err.log",
      merge_logs: false,
      log_date_format: "YYYY-MM-DD HH:mm:ss Z",

      // Environment passed to the process
      env: {
        PYTHONUNBUFFERED: "1",
        PYTHONIOENCODING: "utf-8",
      },

      // Watch is off — the orchestrator uses its own watchdog observers
      watch: false,

      // Kill timeout before SIGKILL is sent on stop/restart
      kill_timeout: 10000,
    },

    // ── Cloud orchestrator (Platinum — draft mode, no live MCP) ─────────────
    // Use this instead of "orchestrator" on the cloud VM.
    // orchestrator.py (local) and orchestrator_cloud.py (cloud) are mutually
    // exclusive — run only one per machine.
    {
      name: "orchestrator_cloud",
      script: "orchestrator_cloud.py",
      interpreter: "python3",
      cwd: __dirname,

      autorestart: true,
      max_restarts: 10,
      restart_delay: 5000,
      min_uptime: "30s",

      out_file: "Logs/pm2_orchestrator_cloud_out.log",
      error_file: "Logs/pm2_orchestrator_cloud_err.log",
      merge_logs: false,
      log_date_format: "YYYY-MM-DD HH:mm:ss Z",

      env: {
        PYTHONUNBUFFERED: "1",
        PYTHONIOENCODING: "utf-8",
      },

      watch: false,
      kill_timeout: 10000,
    },

    // ── Gmail watcher ────────────────────────────────────────────────────────
    {
      name: "gmail_watcher",
      script: "gmail_watcher.py",
      interpreter: "python3",
      cwd: __dirname,

      autorestart: true,
      max_restarts: 10,
      restart_delay: 10000,        // 10 s — Gmail polling is not time-critical
      min_uptime: "30s",

      out_file: "Logs/pm2_gmail_watcher_out.log",
      error_file: "Logs/pm2_gmail_watcher_err.log",
      merge_logs: false,
      log_date_format: "YYYY-MM-DD HH:mm:ss Z",

      env: {
        PYTHONUNBUFFERED: "1",
        PYTHONIOENCODING: "utf-8",
      },

      watch: false,
      kill_timeout: 10000,
    },

    // ── WhatsApp watcher ─────────────────────────────────────────────────────
    // Polls WhatsApp Web every 30 s for keyword-triggered messages.
    // Requires a saved Playwright session (run once: python whatsapp_watcher.py --setup)
    {
      name: "whatsapp_watcher",
      script: "whatsapp_watcher.py",
      interpreter: "python3",
      cwd: __dirname,

      autorestart: true,
      max_restarts: 10,
      restart_delay: 15000,        // 15 s — give browser time to clean up
      min_uptime: "30s",

      out_file: "Logs/pm2_whatsapp_watcher_out.log",
      error_file: "Logs/pm2_whatsapp_watcher_err.log",
      merge_logs: false,
      log_date_format: "YYYY-MM-DD HH:mm:ss Z",

      env: {
        PYTHONUNBUFFERED: "1",
        PYTHONIOENCODING: "utf-8",
      },

      watch: false,
      kill_timeout: 15000,
    },

    // ── A2A Signal Server (Phase 2 — real-time agent-to-agent signalling) ──────
    // Provides HTTP-based signalling as an upgrade over the file-based Signals/
    // protocol.  Runs alongside orchestrator_cloud on the VM, or locally.
    // Requires .env.a2a with A2A_API_KEY set.
    {
      name: "a2a_server",
      script: "a2a_server.py",
      interpreter: "python3",
      cwd: __dirname,

      autorestart: true,
      max_restarts: 10,
      restart_delay: 3000,
      min_uptime: "10s",

      out_file: "Logs/pm2_a2a_server_out.log",
      error_file: "Logs/pm2_a2a_server_err.log",
      merge_logs: false,
      log_date_format: "YYYY-MM-DD HH:mm:ss Z",

      env: {
        PYTHONUNBUFFERED: "1",
        PYTHONIOENCODING: "utf-8",
        // A2A_API_KEY, A2A_HOST, A2A_PORT read from .env.a2a
      },

      watch: false,
      kill_timeout: 5000,
    },

    // ── Daily scheduler (runs at 08:00 — CEO briefing + dashboard update) ──────
    // Uses node-cron style scheduling via PM2 cron_restart.
    // Generates Dashboard_Daily_<date>.md and (on Mondays) CEO Briefing.
    {
      name: "scheduled_daily",
      script: "scheduled_daily.py",
      interpreter: "python3",
      cwd: __dirname,

      // Run once at 08:00 UTC every day, then stop until next trigger
      autorestart: false,
      cron_restart: "0 8 * * *",

      out_file: "Logs/pm2_scheduled_daily_out.log",
      error_file: "Logs/pm2_scheduled_daily_err.log",
      merge_logs: false,
      log_date_format: "YYYY-MM-DD HH:mm:ss Z",

      env: {
        PYTHONUNBUFFERED: "1",
        PYTHONIOENCODING: "utf-8",
      },

      watch: false,
    },

    // ── Health monitor (one-shot, run via cron not as a daemon) ──────────────
    //
    // This entry is provided for manual on-demand runs:
    //   pm2 start ecosystem.config.js --only health_monitor
    //
    // For scheduled 5-minute checks, add this to crontab instead:
    //   */5 * * * *  /path/to/.venv/bin/python /path/to/health_monitor.py \
    //                >> /path/to/Logs/health_cron.log 2>&1
    {
      name: "health_monitor",
      script: "health_monitor.py",
      interpreter: "python3",
      cwd: __dirname,

      // Run once and stop — do NOT auto-restart as a daemon
      autorestart: false,

      out_file: "Logs/pm2_health_monitor_out.log",
      error_file: "Logs/pm2_health_monitor_err.log",
      merge_logs: false,
      log_date_format: "YYYY-MM-DD HH:mm:ss Z",

      env: {
        PYTHONUNBUFFERED: "1",
        PYTHONIOENCODING: "utf-8",
      },

      watch: false,
    },
  ],
};
