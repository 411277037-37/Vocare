"use client";

import {
  Compass,
  Crosshair,
  Lock,
  OctagonAlert,
  RotateCcw,
  RotateCw,
  ShieldCheck,
  Target,
} from "lucide-react";
import { useEffect, useState } from "react";
import { ZONE_DIRECTION_LABELS } from "./geometry";
import {
  CONTROL_COMMAND_LABELS,
  DEFAULT_TRACKING_CONFIG,
  STOP_REASON_LABELS,
  toRos2ControlCommandMessage,
  type TrackingControllerState,
} from "./tracking-controller";

type RobotSimulatorProps = {
  tracking: TrackingControllerState;
  cameraRunning: boolean;
  onRelockTarget: () => void;
};

/**
 * Top-down virtual rover visualization for human tracking simulation.
 * Strictly angular steering simulation only (linear_x = 0; no fake distance from bbox size).
 */
export function RobotSimulator({
  tracking,
  cameraRunning,
  onRelockTarget,
}: RobotSimulatorProps) {
  const [headingDeg, setHeadingDeg] = useState(0);

  // Smoothly rotate virtual rover chassis heading while TURN_LEFT / TURN_RIGHT is active.
  useEffect(() => {
    if (!cameraRunning || tracking.command === "STOP" || tracking.command === "ALIGNED") {
      return;
    }
    const timer = window.setInterval(() => {
      setHeadingDeg((prev) => {
        // Positive angularZ = TURN_LEFT (CCW => negative SVG rotation), negative angularZ = TURN_RIGHT (CW => positive SVG rotation)
        const delta = -tracking.angularZ * 5.2;
        const next = prev + delta;
        return Math.max(-55, Math.min(55, Math.round(next * 10) / 10));
      });
    }, 60);
    return () => window.clearInterval(timer);
  }, [cameraRunning, tracking.angularZ, tracking.command]);

  const target = tracking.lockedTarget;
  const cmd = tracking.command;
  const ros2Control = toRos2ControlCommandMessage(tracking, tracking.lastFrameAtMs ?? 0);

  // Place target blip along a fixed nominal azimuth arc (no fake depth/distance!).
  const fovHalfRad = (38 * Math.PI) / 180;
  const targetOffset = target ? target.smoothedOffsetX : 0;
  const targetAngleRad = targetOffset * fovHalfRad;
  const arcRadius = 118;
  const roverOriginX = 180;
  const roverOriginY = 178;
  const targetSvgX = roverOriginX + Math.sin(targetAngleRad) * arcRadius;
  const targetSvgY = roverOriginY - Math.cos(targetAngleRad) * arcRadius;

  const commandIcon =
    cmd === "TURN_LEFT" ? (
      <RotateCcw aria-hidden="true" />
    ) : cmd === "TURN_RIGHT" ? (
      <RotateCw aria-hidden="true" />
    ) : cmd === "ALIGNED" ? (
      <ShieldCheck aria-hidden="true" />
    ) : (
      <OctagonAlert aria-hidden="true" />
    );

  return (
    <section className="hp-rover-card" aria-label="虛擬自走車控制模擬">
      <header className="hp-rover-head">
        <div>
          <p className="hp-rover-eyebrow">VIRTUAL ROVER SIMULATION</p>
          <h2>人物追蹤與自走車控制模擬</h2>
          <p>
            依據鎖定主目標的平滑水平偏移量產生轉向控制指令；僅進行方向模擬（<code>linear_x = 0</code>），不以人物框大小推算真實距離，後續再整合 LiDAR 安全距離。
          </p>
        </div>

        <div className="hp-rover-actions">
          <button
            type="button"
            className="hp-btn is-secondary"
            onClick={onRelockTarget}
            disabled={!cameraRunning}
          >
            <Target aria-hidden="true" />
            重新鎖定主目標
          </button>
          <button
            type="button"
            className="hp-btn is-secondary"
            onClick={() => setHeadingDeg(0)}
          >
            <Compass aria-hidden="true" />
            車頭歸零
          </button>
        </div>
      </header>

      <div className="hp-rover-grid">
        <div className="hp-rover-arena-wrap">
          <svg
            className="hp-rover-arena"
            viewBox="0 0 360 225"
            role="img"
            aria-label={`虛擬自走車模擬圖：目前指令 ${cmd}，車頭角度 ${headingDeg.toFixed(0)} 度`}
          >
            <defs>
              <linearGradient id="hp-fov-grad" x1="0" y1="1" x2="0" y2="0">
                <stop offset="0%" stopColor="#2d89d6" stopOpacity="0.22" />
                <stop offset="100%" stopColor="#2d89d6" stopOpacity="0.03" />
              </linearGradient>
              <linearGradient id="hp-deadband-grad" x1="0" y1="1" x2="0" y2="0">
                <stop offset="0%" stopColor="#2c8a57" stopOpacity="0.22" />
                <stop offset="100%" stopColor="#2c8a57" stopOpacity="0.04" />
              </linearGradient>
            </defs>

            {/* Subtle range reference ring (explicitly nominal, not LiDAR distance) */}
            <path
              d="M 88 94 A 118 118 0 0 1 272 94"
              fill="none"
              stroke="#ced9e3"
              strokeWidth="1.4"
              strokeDasharray="5 5"
            />
            <text x="180" y="42" textAnchor="middle" fill="#70808f" fontSize="10.5" fontWeight="600">
              方向感知弧線（尚無 LiDAR 距離）
            </text>

            {/* Full camera FOV cone */}
            <path
              d="M 180 178 L 86 64 A 148 148 0 0 1 274 64 Z"
              fill="url(#hp-fov-grad)"
              stroke="#bfd2e2"
              strokeWidth="1"
            />

            {/* Center steering deadband cone (ALIGNED region) */}
            <path
              d="M 180 178 L 156 54 A 126 126 0 0 1 204 54 Z"
              fill="url(#hp-deadband-grad)"
              stroke="#89c9a6"
              strokeWidth="1"
              strokeDasharray="3 3"
            />

            {/* Zone labels inside arena */}
            <text x="98" y="88" textAnchor="middle" fill="#466075" fontSize="11" fontWeight="700">
              左側
            </text>
            <text x="180" y="68" textAnchor="middle" fill="#236947" fontSize="10.5" fontWeight="700">
              對齊死區
            </text>
            <text x="262" y="88" textAnchor="middle" fill="#466075" fontSize="11" fontWeight="700">
              右側
            </text>

            {/* Line of sight from rover to locked person */}
            {target && tracking.stopReason === "none" ? (
              <>
                <line
                  x1={roverOriginX}
                  y1={roverOriginY}
                  x2={targetSvgX}
                  y2={targetSvgY}
                  stroke={cmd === "ALIGNED" ? "#2c8a57" : "#2d89d6"}
                  strokeWidth="2"
                  strokeDasharray="4 4"
                />
                <circle
                  cx={targetSvgX}
                  cy={targetSvgY}
                  r="14"
                  fill={cmd === "ALIGNED" ? "rgba(44,138,87,0.18)" : "rgba(255,71,87,0.18)"}
                />
                <circle
                  cx={targetSvgX}
                  cy={targetSvgY}
                  r="7.5"
                  fill={cmd === "ALIGNED" ? "#2c8a57" : "#ff4757"}
                  stroke="#ffffff"
                  strokeWidth="2.2"
                />
                <text
                  x={targetSvgX}
                  y={targetSvgY - 17}
                  textAnchor="middle"
                  fill="#1f3647"
                  fontSize="11"
                  fontWeight="700"
                >
                  目標 #{target.personId}
                </text>
              </>
            ) : null}

            {/* Directional turn arc indicator around rover */}
            {cmd === "TURN_LEFT" ? (
              <path
                d="M 150 152 A 38 38 0 0 0 142 178"
                fill="none"
                stroke="#1e78c8"
                strokeWidth="3.2"
                strokeLinecap="round"
              />
            ) : null}
            {cmd === "TURN_RIGHT" ? (
              <path
                d="M 210 152 A 38 38 0 0 1 218 178"
                fill="none"
                stroke="#5b5ce6"
                strokeWidth="3.2"
                strokeLinecap="round"
              />
            ) : null}

            {/* Virtual Rover Chassis (rotates smoothly by headingDeg) */}
            <g transform={`translate(${roverOriginX} ${roverOriginY}) rotate(${headingDeg})`}>
              {/* Left & right wheels */}
              <rect x="-25" y="-14" width="6" height="28" rx="3" fill="#2c3e50" />
              <rect x="19" y="-14" width="6" height="28" rx="3" fill="#2c3e50" />
              {/* Chassis body */}
              <rect
                x="-19"
                y="-22"
                width="38"
                height="44"
                rx="10"
                fill={cmd === "STOP" ? "#546473" : cmd === "ALIGNED" ? "#267a50" : "#2d5d84"}
                stroke="#ffffff"
                strokeWidth="2"
              />
              {/* Front camera / heading nose arrow */}
              <polygon points="0,-16 -7,-5 7,-5" fill="#ffffff" />
              <circle cx="0" cy="7" r="4" fill="rgba(255,255,255,0.75)" />
            </g>

            {/* Footer heading readout inside SVG */}
            <text x="180" y="216" textAnchor="middle" fill="#5d6a75" fontSize="11" fontWeight="600">
              虛擬車體朝向：{headingDeg > 0 ? `偏右 +${headingDeg.toFixed(0)}°` : headingDeg < 0 ? `偏左 ${headingDeg.toFixed(0)}°` : "正前方 0°"}
            </text>
          </svg>
        </div>

        <div className="hp-rover-telemetry">
          <div className={`hp-cmd-banner is-${cmd.toLowerCase()}`} role="status">
            <span className="hp-cmd-icon">{commandIcon}</span>
            <div>
              <small>即時模擬控制指令</small>
              <strong>{CONTROL_COMMAND_LABELS[cmd]}</strong>
              <p>
                {cmd === "STOP"
                  ? `安全停止原因：${STOP_REASON_LABELS[tracking.stopReason]}`
                  : tracking.pendingCommand
                    ? `防抖動確認中（${tracking.pendingCount}/${DEFAULT_TRACKING_CONFIG.debounceFrames} 幀 → ${tracking.pendingCommand}）`
                    : "已通過 EMA 平滑、死區與防抖動確認"}
              </p>
            </div>
          </div>

          <dl className="hp-rover-metrics">
            <div>
              <dt><Lock aria-hidden="true" />鎖定主目標</dt>
              <dd>
                {target
                  ? `#${target.personId}（${ZONE_DIRECTION_LABELS[target.zone]}）`
                  : "未鎖定"}
              </dd>
            </div>
            <div>
              <dt><Crosshair aria-hidden="true" />平滑偏移 offset_x</dt>
              <dd>
                {target
                  ? `${target.smoothedOffsetX >= 0 ? "+" : ""}${target.smoothedOffsetX.toFixed(2)}`
                  : "—"}
              </dd>
            </div>
            <div>
              <dt><Compass aria-hidden="true" />模擬角速度 angular_z</dt>
              <dd>
                {`${tracking.angularZ >= 0 ? "+" : ""}${tracking.angularZ.toFixed(2)} rad/s`}
              </dd>
            </div>
            <div>
              <dt><ShieldCheck aria-hidden="true" />線速度 linear_x</dt>
              <dd>0.00 m/s（待 LiDAR）</dd>
            </div>
          </dl>

          <div className="hp-rover-guards">
            <span className="hp-guard-tag">
              死區 ±{DEFAULT_TRACKING_CONFIG.turnEnterThreshold.toFixed(2)}（回正 ±{DEFAULT_TRACKING_CONFIG.turnExitThreshold.toFixed(2)}）
            </span>
            <span className="hp-guard-tag">
              防抖動 {DEFAULT_TRACKING_CONFIG.debounceFrames} 幀 · EMA α={DEFAULT_TRACKING_CONFIG.emaAlpha}
            </span>
            <span className="hp-guard-tag is-mirror">
              {tracking.mirrored
                ? "鏡像模式：畫面與轉向座標已同步翻轉（畫面左 → TURN_LEFT）"
                : "實景模式：前鏡頭座標直出（畫面左 → TURN_LEFT）"}
            </span>
            {tracking.multiPersonHoldActive ? (
              <span className="hp-guard-tag is-lock">
                多人情境防跳轉：持續鎖定目標 #{target?.personId}
              </span>
            ) : null}
          </div>

          <details className="hp-ros-preview">
            <summary>ROS 2 控制指令預覽（vocare.rover_control_cmd.v1 / cmd_vel 對應）</summary>
            <pre>{JSON.stringify(ros2Control, null, 2)}</pre>
          </details>
        </div>
      </div>
    </section>
  );
}

