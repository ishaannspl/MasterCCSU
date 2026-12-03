module.exports = {
  apps: [
    {
      name: 'ccsu-bot',
      script: 'bot.js',
      watch: false,
      max_memory_restart: '2G',
      restart_delay: 5000,
      env: {
        NODE_ENV: 'production',
        TZ: 'Asia/Kolkata',
        // Dashboard login comes from bot-config.json (dashboard.user / dashboard.password).
        // Uncomment to override it here instead:
        // DASHBOARD_PASS: 'another-password',
        // PORT: 3000,
        // DASHBOARD_HOST: '0.0.0.0',   // network address the dashboard listens on (0.0.0.0 = reachable from other machines)
      },
    },
  ],
}
