import assert from 'node:assert/strict';
import test from 'node:test';
import { clientModuleUrl } from './client-modules.mjs';

const {
  applyMirrorNormX,
  checkStaleWatchdog,
  createInitialTrackingState,
  DEFAULT_TRACKING_CONFIG,
  forceSafetyStop,
  stepTrackingController,
  toRos2ControlCommandMessage,
} = await import(await clientModuleUrl('../app/human-perception/tracking-controller.ts'));

function makePerson(id, normX, normY = 0.5, opts = {}) {
  return {
    id,
    is_primary: opts.is_primary ?? id === 1,
    source: 'yolo+mediapipe',
    box: [100, 100, 220, 400],
    center: {
      x: normX * 640,
      y: normY * 480,
      norm_x: normX,
      norm_y: normY,
      offset_x: (normX - 0.5) * 2,
    },
    zone: normX < 1 / 3 ? 'left' : normX <= 2 / 3 ? 'center' : 'right',
    relative_direction: normX < 1 / 3 ? '左側' : normX <= 2 / 3 ? '中央' : '右側',
    posture: opts.posture ?? 'walking',
    posture_label: '站立／移動 (walking)',
    confidence: opts.confidence ?? 0.9,
    partially_occluded: false,
  };
}

function makeFrame(persons, timestampMs = 1000) {
  const primary = persons[0] ?? null;
  return {
    success: true,
    timestamp_ms: timestampMs,
    frame_width: 640,
    frame_height: 480,
    detected: persons.length > 0,
    status: persons.length === 0 ? 'no_person' : persons.length > 1 ? 'multiple_persons' : 'single_person',
    status_label: 'ok',
    person_count: persons.length,
    persons,
    primary_target: primary
      ? {
          person_id: primary.id,
          center_x: primary.center.x,
          center_y: primary.center.y,
          norm_x: primary.center.norm_x,
          norm_y: primary.center.norm_y,
          offset_x: primary.center.offset_x,
          zone: primary.zone,
          relative_direction: primary.relative_direction,
          posture: primary.posture,
          posture_label: primary.posture_label,
          confidence: primary.confidence,
          partially_occluded: false,
        }
      : null,
    skeleton: { detected: persons.length > 0, complete: true, visible_landmarks: 30, total_landmarks: 33, landmarks: [], connections: [] },
    zones: { left_max: 0.3333, right_min: 0.6667 },
    fall_detection: { candidate: false, fall_like: false, final_condition: false, reason: 'ok', ratio: 0.5 },
    models: { detector: 'best.pt', pose: 'MediaPipe Pose', reused_existing: true },
  };
}

test('generates TURN_LEFT, ALIGNED, TURN_RIGHT with debounce, EMA smoothing, and deadband hysteresis', () => {
  let state = createInitialTrackingState(false);

  // Person clearly on the left (norm_x = 0.2 -> offset_x = -0.6): requires 2 debounce frames.
  state = stepTrackingController(state, makeFrame([makePerson(1, 0.2)], 1000), 1000, false);
  assert.equal(state.command, 'STOP');
  assert.equal(state.pendingCommand, 'TURN_LEFT');

  state = stepTrackingController(state, makeFrame([makePerson(1, 0.2)], 1200), 1200, false);
  assert.equal(state.command, 'TURN_LEFT');
  assert.ok(state.angularZ > 0, 'ROS 2 REP-103: TURN_LEFT must produce positive angular_z');

  // Single-frame jitter spike to the right must NOT flip the command immediately.
  state = stepTrackingController(state, makeFrame([makePerson(1, 0.48)], 1400), 1400, false);
  assert.equal(state.command, 'TURN_LEFT');

  // Moving smoothly into center deadband transitions cleanly to ALIGNED after smoothing + debounce.
  for (let i = 0; i < 6; i++) {
    state = stepTrackingController(state, makeFrame([makePerson(1, 0.5)], 1600 + i * 200), 1600 + i * 200, false);
  }
  assert.equal(state.command, 'ALIGNED');
  assert.equal(state.angularZ, 0);

  // Moving smoothly to the right side produces TURN_RIGHT (negative angular_z).
  for (let i = 0; i < 6; i++) {
    state = stepTrackingController(state, makeFrame([makePerson(1, 0.85)], 3000 + i * 200), 3000 + i * 200, false);
  }
  assert.equal(state.command, 'TURN_RIGHT');
  assert.ok(state.angularZ < 0, 'ROS 2 REP-103: TURN_RIGHT must produce negative angular_z');

  const rosCmd = toRos2ControlCommandMessage(state, 4200);
  assert.equal(rosCmd.schema, 'vocare.rover_control_cmd.v1');
  assert.equal(rosCmd.linear_x, 0);
  assert.equal(rosCmd.distance_source, 'none_awaiting_lidar');
});

test('multi-person tracking keeps lock on original target and STOPs instead of hijacking', () => {
  let state = createInitialTrackingState(false);

  // Lock onto person at left (norm_x = 0.22).
  state = stepTrackingController(state, makeFrame([makePerson(1, 0.22, 0.5)], 1000), 1000, false);
  state = stepTrackingController(state, makeFrame([makePerson(1, 0.23, 0.5)], 1200), 1200, false);
  assert.equal(state.command, 'TURN_LEFT');
  assert.equal(state.lockedTarget?.personId, 1);

  // A second higher-confidence person enters on the right as id=1 while original target becomes id=2.
  const multiFrame = makeFrame(
    [
      makePerson(1, 0.82, 0.5, { is_primary: true, confidence: 0.99 }),
      makePerson(2, 0.24, 0.5, { is_primary: false, confidence: 0.85 }),
    ],
    1400,
  );
  state = stepTrackingController(state, multiFrame, 1400, false);
  assert.equal(state.lockedTarget?.personId, 2, 'must stay locked on spatial match near x=0.24');
  assert.equal(state.multiPersonHoldActive, true);
  assert.equal(state.command, 'TURN_LEFT');

  // If the locked target leaves while only the right-side bystander remains, immediately STOP instead of jumping!
  const bystanderOnly = makeFrame([makePerson(1, 0.82, 0.5, { is_primary: true, confidence: 0.99 })], 1600);
  state = stepTrackingController(state, bystanderOnly, 1600, false);
  assert.equal(state.command, 'STOP');
  assert.equal(state.stopReason, 'target_lost');
});

test('immediate STOP on disappearance, stale data timeout, and connection loss', () => {
  let state = createInitialTrackingState(false);
  state = stepTrackingController(state, makeFrame([makePerson(1, 0.2)], 1000), 1000, false);
  state = stepTrackingController(state, makeFrame([makePerson(1, 0.2)], 1200), 1200, false);
  assert.equal(state.command, 'TURN_LEFT');

  // Immediate STOP (0-frame delay) when frame has no person.
  const emptyStop = stepTrackingController(state, makeFrame([], 1400), 1400, false);
  assert.equal(emptyStop.command, 'STOP');
  assert.equal(emptyStop.angularZ, 0);

  // Stale data watchdog forces STOP after staleTimeoutMs.
  const staleStop = checkStaleWatchdog(state, 1200 + DEFAULT_TRACKING_CONFIG.staleTimeoutMs + 50, true);
  assert.equal(staleStop.command, 'STOP');
  assert.equal(staleStop.stopReason, 'data_stale');

  // Connection loss forces immediate STOP.
  const connStop = forceSafetyStop(state, 'connection_lost', true);
  assert.equal(connStop.command, 'STOP');
  assert.equal(connStop.stopReason, 'connection_lost');
  assert.equal(connStop.lockedTarget, null);
});

test('mirror mode keeps screen direction and steering command consistent', () => {
  // Raw camera norm_x = 0.80 is on the RIGHT in raw mode -> TURN_RIGHT.
  // In mirrored mode, norm_x = 0.80 appears on screen LEFT (mirrored norm_x = 0.20) -> TURN_LEFT!
  assert.equal(applyMirrorNormX(0.8, false), 0.8);
  assert.equal(applyMirrorNormX(0.8, true), 0.2);

  let mirroredState = createInitialTrackingState(true);
  mirroredState = stepTrackingController(mirroredState, makeFrame([makePerson(1, 0.8)], 1000), 1000, true);
  mirroredState = stepTrackingController(mirroredState, makeFrame([makePerson(1, 0.8)], 1200), 1200, true);
  assert.equal(mirroredState.command, 'TURN_LEFT');
  assert.equal(mirroredState.lockedTarget?.zone, 'left');
  assert.ok(mirroredState.angularZ > 0);
});
