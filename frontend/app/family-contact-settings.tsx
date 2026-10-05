"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  vocareApi,
  type ApiSession,
  type ApiFamilyLink,
  type FamilyPermissionField,
} from "./vocare-api";

export type FamilyLinkChanges = Partial<
  Pick<ApiFamilyLink, FamilyPermissionField | "emergency_priority">
>;

export type LinkedFamily = {
  id: number;
  name: string;
  relationship_label?: string;
  link: ApiFamilyLink;
};

export async function loadLinkedFamily(
  session: ApiSession,
  seniorId: number,
): Promise<LinkedFamily[]> {
  const members = await vocareApi.familyMembers(session, seniorId);

  return Promise.all(
    members.map(async (member) => ({
      ...member,
      link: await vocareApi.familyLink(session, seniorId, member.id),
    })),
  );
}

type Props = {
  session: ApiSession;
  seniorId: number;
  options: {
    key: FamilyPermissionField;
    title: string;
    copy: string;
  }[];
  groups: {
    id: string;
    title: string;
    keys: FamilyPermissionField[];
  }[];
  onSave: (
    id: number,
    changes: FamilyLinkChanges,
  ) => Promise<ApiFamilyLink>;
  onInvite: () => void;
};

export function FamilyContactSettings(props: Props) {
  return (
    <Settings
      key={`${props.session.profileId}:${props.seniorId}`}
      {...props}
    />
  );
}

function Settings({
  session,
  seniorId,
  options,
  groups,
  onSave,
  onInvite,
}: Props) {
  const [families, setFamilies] = useState<LinkedFamily[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState("");
  const [status, setStatus] = useState<Record<number, string>>({});
  const [expanded, setExpanded] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);

  const lock = useRef(false);
  const sequence = useRef(0);
  const alive = useRef(true);

  const load = useCallback(async () => {
    if (lock.current) return;

    const generation = ++sequence.current;

    try {
      const rows = await loadLinkedFamily(session, seniorId);

      if (!alive.current || generation !== sequence.current) return;

      setFamilies(rows);
      setError("");
    } catch {
      if (alive.current && generation === sequence.current) {
        setFamilies([]);
        setError("暫時無法取得分享設定，請稍後再試。");
      }
    } finally {
      if (alive.current && generation === sequence.current) {
        setLoaded(true);
      }
    }
  }, [session, seniorId]);

  useEffect(() => {
    alive.current = true;
    let active = true;

    const refresh = () => {
      if (active) void load();
    };

    queueMicrotask(refresh);

    const timer = window.setInterval(refresh, 5000);
    window.addEventListener("focus", refresh);

    return () => {
      active = false;
      alive.current = false;
      ++sequence.current;
      window.clearInterval(timer);
      window.removeEventListener("focus", refresh);
    };
  }, [load]);

  async function save(id: number, changes: FamilyLinkChanges) {
    if (lock.current) return;

    lock.current = true;
    const generation = ++sequence.current;

    setBusy(true);
    setStatus((current) => ({
      ...current,
      [id]: "儲存中…",
    }));

    try {
      const updated = await onSave(id, changes);

      if (!alive.current || generation !== sequence.current) return;

      ++sequence.current;

      setFamilies((current) =>
        current.map((member) =>
          member.id === id
            ? {
                ...member,
                link: updated,
              }
            : changes.emergency_priority != null &&
                member.link.emergency_priority ===
                  changes.emergency_priority
              ? {
                  ...member,
                  link: {
                    ...member.link,
                    emergency_priority: null,
                  },
                }
              : member,
        ),
      );

      setStatus((current) => ({
        ...current,
        [id]: "分享設定已儲存",
      }));
    } catch {
      if (alive.current && generation === sequence.current) {
        setStatus((current) => ({
          ...current,
          [id]: "分享設定沒有變更，請稍後再試。",
        }));
      }
    } finally {
      lock.current = false;

      if (alive.current) {
        setBusy(false);
      }
    }
  }

  return (
    <div className="family-settings" data-family-permissions>
      <p>
        你可以隨時調整每位家人的分享內容。緊急留言只會傳給你確認的對象，不代表已撥號或已讀。
      </p>

      {error ? (
        <p role="alert">
          {error}
          <button onClick={() => void load()}>重新嘗試</button>
        </p>
      ) : !loaded ? (
        <p role="status">正在取得分享設定…</p>
      ) : !families.length ? (
        <>
          <p>目前還沒有已連結的家人。</p>
          <p>
            請到「帳號與登入」邀請家人；家人接受後，就能在這裡設定分享內容。
          </p>
          <button onClick={onInvite}>前往帳號與登入</button>
        </>
      ) : null}

      {families.length > 0 && (
        <button onClick={onInvite}>邀請家人</button>
      )}

      {families.map((member) => (
        <section
          key={member.id}
          className="family-settings-person"
          aria-label={`${member.name}的分享設定`}
        >
          <h3>
            {member.name}
            {member.relationship_label
              ? `（${member.relationship_label}）`
              : ""}
          </h3>

          <label>
            緊急聯絡順位
            <select
              disabled={busy}
              value={member.link.emergency_priority ?? ""}
              onChange={(event) =>
                void save(member.id, {
                  emergency_priority: event.target.value
                    ? (Number(event.target.value) as 1 | 2)
                    : null,
                })
              }
            >
              <option value="">未設定</option>
              <option value="1">主要緊急聯絡人</option>
              <option value="2">備用緊急聯絡人</option>
            </select>
          </label>

          <p>更換順位會清除原本同順位的設定；未設定備用也可以。</p>

          <p>
            可查看警報與求助紀錄：
            {member.link.can_receive_alerts ? "已開啟" : "已關閉"}
            （僅為查看授權，不代表推播、簡訊或即時通知）
          </p>

          {groups.map((group) => {
            const id = `${member.id}-${group.id}`;
            const open = expanded.includes(id);
            const count = group.keys.filter(
              (key) => member.link[key],
            ).length;

            return (
              <section className="permission-group" key={id}>
                <h4>
                  <button
                    className="permission-group-toggle"
                    aria-expanded={open}
                    aria-controls={`permission-${id}`}
                    onClick={() =>
                      setExpanded((current) =>
                        open
                          ? current.filter((value) => value !== id)
                          : [...current, id],
                      )
                    }
                  >
                    <span>{group.title}</span>
                    <span>
                      已分享 {count}／{group.keys.length} 項・
                      {open ? "收合" : "展開"}
                    </span>
                  </button>
                </h4>

                <div
                  id={`permission-${id}`}
                  hidden={!open}
                  className="setting-list"
                >
                  {open &&
                    group.keys.map((key) => {
                      const option = options.find(
                        (item) => item.key === key,
                      )!;

                      return (
                        <button
                          key={key}
                          disabled={busy}
                          aria-pressed={Boolean(member.link[key])}
                          onClick={() =>
                            void save(member.id, {
                              [key]: !member.link[key],
                            })
                          }
                        >
                          <span>
                            <strong>{option.title}</strong>
                            <small>
                              {option.copy}・
                              {member.link[key]
                                ? "已開啟"
                                : "已關閉"}
                            </small>
                          </span>

                          <i
                            aria-hidden="true"
                            className={
                              member.link[key] ? "on" : ""
                            }
                          >
                            <b />
                          </i>
                        </button>
                      );
                    })}
                </div>
              </section>
            );
          })}

          <p
            role={
              status[member.id]?.includes("沒有變更")
                ? "alert"
                : "status"
            }
          >
            {status[member.id]}
          </p>
        </section>
      ))}
    </div>
  );
}