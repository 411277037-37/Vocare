import assert from 'node:assert/strict';
import test from 'node:test';
import {
  classifyHorizontalZone,
  computeCenterOffsetX,
  derivePresenceStatus,
  toRos2HumanPositionMessage,
} from '../app/human-perception/geometry.ts';

test('classifyHorizontalZone splits frame horizontally into left, center, right', () => {
  assert.equal(classifyHorizontalZone(0.1), 'left');
  assert.equal(classifyHorizontalZone(0.33), 'left');
  assert.equal(classifyHorizontalZone(0.5), 'center');
  assert.equal(classifyHorizontalZone(0.66), 'center');
  assert.equal(classifyHorizontalZone(0.75), 'right');
  assert.equal(computeCenterOffsetX(0.0), -1);
  assert.equal(computeCenterOffsetX(0.5), 0);
  assert.equal(computeCenterOffsetX(1.0), 1);
});

test('derivePresenceStatus handles single, multiple, partial occlusion, person left, and no person', () => {
  const baseFrame = {
    success: true,
    timestamp_ms: 1000,
    frame_width: 640,
    frame_height: 480,
    detected: true,
    status: 'single_person',
    status_label: '已偵測到人物',
    person_count: 1,
    persons: [],
    primary_target: {
      person_id: 1,
      center_x: 320,
      center_y: 240,
      norm_x: 0.5,
      norm_y: 0.5,
      offset_x: 0,
      zone: 'center',
      relative_direction: '中央',
      posture: 'walking',
      posture_label: '站立／移動 (walking)',
      confidence: 0.92,
      partially_occluded: false,
    },
    skeleton: { detected: true, complete: true, visible_landmarks: 30, total_landmarks: 33, landmarks: [], connections: [] },
    zones: { left_max: 0.3333, right_min: 0.6667 },
    fall_detection: { candidate: false, fall_like: false, final_condition: false, reason: 'ok', ratio: 0.5 },
    models: { detector: 'best.pt', pose: 'MediaPipe Pose', reused_existing: true },
  };

  assert.equal(derivePresenceStatus(baseFrame, 1000, 1100).status, 'single_person');
  assert.equal(derivePresenceStatus({ ...baseFrame, person_count: 2, status: 'multiple_persons' }, 1000, 1100).status, 'multiple_persons');
  assert.equal(derivePresenceStatus({ ...baseFrame, status: 'partial_occlusion' }, 1000, 1100).status, 'partial_occlusion');

  const emptyFrame = { ...baseFrame, detected: false, person_count: 0, status: 'no_person', primary_target: null };
  assert.equal(derivePresenceStatus(emptyFrame, 1000, 2000).status, 'person_left');
  assert.equal(derivePresenceStatus(emptyFrame, 1000, 6000).status, 'no_person');

  const rosMsg = toRos2HumanPositionMessage(baseFrame, 'single_person');
  assert.equal(rosMsg.schema, 'vocare.human_perception.v1');
  assert.equal(rosMsg.primary_target?.zone, 'center');
  assert.equal(rosMsg.primary_target?.confidence, 0.92);
});

