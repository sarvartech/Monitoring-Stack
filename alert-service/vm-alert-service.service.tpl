[Unit]
Description=Enterprise VM Monitoring - Telegram Alert & Screenshot Service
After=network-online.target grafana-server.service
Wants=network-online.target

[Service]
Type=simple
User=__SERVICE_USER__
Group=__SERVICE_USER__
WorkingDirectory=__INSTALL_DIR__/alert-service
Environment=ENV_FILE=__INSTALL_DIR__/.env
Environment=PYTHONUNBUFFERED=1
ExecStart=__INSTALL_DIR__/alert-service/venv/bin/python main.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
