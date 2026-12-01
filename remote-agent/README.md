# remote-agent/

Agent 主機用私人 CA（`scripts/agent_tls.py`）時，把主機給你的 `ca.pem` 放在這裡，並在 `backend/.env` 設定
`VOCARE_AGENT_CA_FILE=/run/vocare-agent/ca.pem`。CA 憑證是公開資訊；服務金鑰不要放在這裡。
主機用 `tailscale serve` 等公開信任的憑證時不需要這個檔案。
