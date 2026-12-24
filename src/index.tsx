import { useEffect, useMemo, useRef, useState } from "react";
import { FaBolt, FaSyncAlt } from "react-icons/fa";
import {
  ButtonItem,
  ConfirmModal,
  Dropdown,
  PanelSection,
  PanelSectionRow,
  SliderField,
  TextField,
  ToggleField,
  showModal,
  staticClasses,
} from "@decky/ui";
import {
  addEventListener,
  callable,
  definePlugin,
  removeEventListener,
  toaster,
} from "@decky/api";
import { startCurrentGameDetection, useCurrentGame } from "./currentGame";

type PowerContext = {
  source?: string;
  online?: boolean | null;
  battery_percent?: number | null;
  status?: string | null;
};

type AppContext = {
  app_id?: string | null;
  app_name?: string | null;
  running?: boolean;
};

type DisplayContext = {
  mode?: string;
  note?: string | null;
};

type TelemetryStatus = {
  available?: boolean;
  mode?: string;
  detail?: string;
  source?: string | null;
  path?: string | null;
  last_sample_age_ms?: number | null;
  last_window?: { valid?: boolean; avg_fps?: number; sample_count?: number; reason?: string } | null;
};

type TelemetryTestResult = {
  ok?: boolean;
  reason?: string;
  status?: TelemetryStatus;
  window?: { valid?: boolean; avg_fps?: number; sample_count?: number; reason?: string; source?: string | null } | null;
};

type DeckPilotStatus = {
  version?: string;
  phase?: string;
  message?: string;
  enabled?: boolean;
  manual_enabled?: boolean;
  manual_tdp_w?: number;
  target_fps?: number;
  applied_tdp_w?: number | null;
  profile_key?: string | null;
  last_error?: string | null;
  context?: { power?: PowerContext; app?: AppContext; display?: DisplayContext };
  telemetry?: TelemetryStatus;
  power_capabilities?: Record<string, unknown>;
};

type DeckPilotSettings = {
  floor_tdp_w?: number;
  ac_ceiling_tdp_w?: number;
  battery_ceiling_tdp_w?: number;
  ac_default_manual_tdp_w?: number;
  battery_default_manual_tdp_w?: number;
  aggressiveness?: string;
  restore_on_game_exit?: boolean;
  telemetry_enabled?: boolean;
  telemetry_path?: string;
  telemetry_format?: string;
  telemetry_stale_seconds?: number;
  render_preset?: string;
  pause_below_battery_percent?: number;
};

type DeckPilotProfile = {
  key?: string;
  tdp_w?: number;
  manual?: boolean;
  status?: string;
  reason?: string;
  app_name?: string;
  app_id?: string | null;
  power_source?: string;
  display_mode?: string;
  target_fps?: number;
  render_preset?: string;
  updated_at?: number;
};

type RenderPreset = {
  id: string;
  label: string;
  render_resolution?: string;
  upscaler?: string;
  target_fps?: string;
  notes?: string;
  launch_options_hint?: string;
  reason?: string;
};

type Diagnostic = {
  ts?: number;
  kind?: string;
  details?: Record<string, unknown>;
};

type OkResult = { ok?: boolean; reason?: string; tdp_w?: number | null };

type DeckPilotSnapshot = {
  status: DeckPilotStatus;
  settings: DeckPilotSettings;
  profiles: DeckPilotProfile[];
  diagnostics: Diagnostic[];
  render_presets: RenderPreset[];
  render_recommendation: RenderPreset;
};

const getSnapshot = callable<[], DeckPilotSnapshot>("get_snapshot");
const updateSettings = callable<[Record<string, unknown>], DeckPilotStatus>("update_settings");
const testTelemetry = callable<[number], TelemetryTestResult>("test_telemetry");
const setEnabled = callable<[boolean], DeckPilotStatus>("set_enabled");
const setTargetFps = callable<[number], DeckPilotStatus>("set_target_fps");
const triggerTune = callable<[], DeckPilotStatus>("trigger_tune");
const resetProfile = callable<[], DeckPilotStatus>("reset_current_profile");
const setManualMode = callable<[boolean], DeckPilotStatus>("set_manual_mode");
const setManualTdp = callable<[number], DeckPilotStatus>("set_manual_tdp");
const deleteProfile = callable<[string], OkResult>("delete_profile");
const renameProfile = callable<[string, string], OkResult>("rename_profile");
const applyProfile = callable<[string], OkResult>("apply_profile");
const updateAppContext = callable<[string | null, string | null, boolean], DeckPilotStatus>("update_app_context");

const HIGH_TDP_CONFIRM_THRESHOLD = 15;

function confirmHighTdp(tdpW: number, onConfirm: () => void, onCancel?: () => void): void {
  showModal(
    <ConfirmModal
      strTitle="Apply high TDP?"
      strDescription={`${tdpW} W is above the default ${HIGH_TDP_CONFIRM_THRESHOLD} W cap. Continue?`}
      strOKButtonText="Apply"
      onOK={onConfirm}
      onCancel={onCancel}
    />,
  );
}

function fmt(value: unknown): string {
  if (value === null || value === undefined || value === "") return "unknown";
  return String(value);
}

function Content() {
  const [status, setStatus] = useState<DeckPilotStatus | null>(null);
  const [settings, setSettings] = useState<DeckPilotSettings>({});
  const [profiles, setProfiles] = useState<DeckPilotProfile[]>([]);
  const [diagnostics, setDiagnostics] = useState<Diagnostic[]>([]);
  const [telemetryTest, setTelemetryTest] = useState<TelemetryTestResult | null>(null);
  const [renderPresets, setRenderPresets] = useState<RenderPreset[]>([]);
  const [renderRecommendation, setRenderRecommendation] = useState<RenderPreset | null>(null);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState<{ phase?: string; step?: number; tdp_w?: number } | null>(null);
  const [tdpDraft, setTdpDraft] = useState(12);
  const [telemetryPathDraft, setTelemetryPathDraft] = useState("");
  const [safetyDraft, setSafetyDraft] = useState({ floor: 4, acCeiling: 15, batteryCeiling: 15 });
  const [renameKey, setRenameKey] = useState<string | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const tdpTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const settingsTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const currentGame = useCurrentGame();

  const applySnapshot = (snapshot: DeckPilotSnapshot) => {
    setStatus(snapshot.status);
    setSettings(snapshot.settings);
    setProfiles(snapshot.profiles);
    setDiagnostics(snapshot.diagnostics);
    setRenderPresets(snapshot.render_presets);
    setRenderRecommendation(snapshot.render_recommendation);
    setTelemetryPathDraft(snapshot.settings.telemetry_path || "");
    setSafetyDraft({
      floor: snapshot.settings.floor_tdp_w ?? 4,
      acCeiling: snapshot.settings.ac_ceiling_tdp_w ?? 15,
      batteryCeiling: snapshot.settings.battery_ceiling_tdp_w ?? 15,
    });
  };

  const refresh = async () => {
    try {
      applySnapshot(await getSnapshot());
    } catch (e) {
      console.error("DeckPilot refresh failed", e);
      toaster.toast({ title: "DeckPilot", body: "Failed to fetch plugin state" });
    }
  };

  useEffect(() => {
    let mounted = true;
    const safeRefresh = async () => {
      try {
        const snapshot = await getSnapshot();
        if (!mounted) return;
        applySnapshot(snapshot);
      } catch (e) {
        console.error("DeckPilot initial refresh failed", e);
      }
    };
    safeRefresh();
    const onStatus = (payload: DeckPilotStatus) => {
      if (mounted) setStatus(payload);
    };
    const onProgress = (payload: { phase?: string; step?: number; tdp_w?: number }) => {
      if (mounted) setProgress(payload);
    };
    addEventListener("deckpilot_status", onStatus);
    addEventListener("deckpilot_progress", onProgress);
    return () => {
      mounted = false;
      removeEventListener("deckpilot_status", onStatus);
      removeEventListener("deckpilot_progress", onProgress);
      if (tdpTimer.current) clearTimeout(tdpTimer.current);
      if (settingsTimer.current) clearTimeout(settingsTimer.current);
    };
  }, []);

  useEffect(() => {
    if (typeof status?.manual_tdp_w === "number") setTdpDraft(status.manual_tdp_w);
  }, [status?.manual_tdp_w]);

  const power = status?.context?.power;
  const app = status?.context?.app;
  const display = status?.context?.display;
  const telemetry = status?.telemetry;
  const hasGame = !!currentGame || !!app?.running;

  const telemetryLabel = useMemo(() => {
    if (!telemetry) return "unknown";
    const mode = telemetry.mode || (telemetry.available ? "available" : "limited");
    const age = telemetry.last_sample_age_ms != null ? `, age ${Math.round(telemetry.last_sample_age_ms)}ms` : "";
    return `${mode}${telemetry.source ? ` (${telemetry.source}${age})` : age}${telemetry.detail ? ` — ${telemetry.detail}` : ""}`;
  }, [telemetry]);

  const runAction = async (action: () => Promise<DeckPilotStatus>, okMsg?: string) => {
    setBusy(true);
    try {
      setStatus(await action());
      await refresh();
      if (okMsg) toaster.toast({ title: "DeckPilot", body: okMsg });
    } catch (e) {
      console.error("DeckPilot action failed", e);
      toaster.toast({ title: "DeckPilot", body: "Action failed (see logs)" });
    } finally {
      setBusy(false);
    }
  };

  const runSettingsUpdate = async (patch: Record<string, unknown>, okMsg?: string) => {
    setBusy(true);
    try {
      await updateSettings(patch);
      await refresh();
      if (okMsg) toaster.toast({ title: "DeckPilot", body: okMsg });
    } catch (e) {
      console.error("DeckPilot settings update failed", e);
      toaster.toast({ title: "DeckPilot", body: "Failed to update settings" });
    } finally {
      setBusy(false);
    }
  };

  const runTelemetryTest = async () => {
    setBusy(true);
    try {
      const result = await testTelemetry(3);
      setTelemetryTest(result);
      toaster.toast({ title: "DeckPilot", body: result.ok ? "Telemetry test passed" : "Telemetry test failed" });
      await refresh();
    } catch (e) {
      console.error("DeckPilot telemetry test failed", e);
      toaster.toast({ title: "DeckPilot", body: "Telemetry test failed" });
    } finally {
      setBusy(false);
    }
  };

  const scheduleSettingsUpdate = (patch: Record<string, unknown>) => {
    if (settingsTimer.current) clearTimeout(settingsTimer.current);
    settingsTimer.current = setTimeout(() => {
      void runSettingsUpdate(patch);
    }, 350);
  };

  const runProfileAction = async (action: () => Promise<OkResult>, okMsg?: string) => {
    setBusy(true);
    try {
      const result = await action();
      if (result && result.ok === false) {
        toaster.toast({ title: "DeckPilot", body: result.reason || "Profile action failed" });
      } else if (okMsg) {
        toaster.toast({ title: "DeckPilot", body: okMsg });
      }
      await refresh();
    } catch (e) {
      console.error("DeckPilot profile action failed", e);
      toaster.toast({ title: "DeckPilot", body: "Profile action failed" });
    } finally {
      setBusy(false);
    }
  };

  const applyManualTdp = async (value: number) => {
    try {
      setStatus(await setManualTdp(value));
      await refresh();
    } catch (e) {
      console.error("DeckPilot set_manual_tdp failed", e);
      toaster.toast({ title: "DeckPilot", body: "Failed to apply TDP" });
    }
  };

  const scheduleManualTdp = (value: number) => {
    setTdpDraft(value);
    if (tdpTimer.current) clearTimeout(tdpTimer.current);
    tdpTimer.current = setTimeout(() => {
      const previous = status?.manual_tdp_w ?? 12;
      if (value > HIGH_TDP_CONFIRM_THRESHOLD && previous <= HIGH_TDP_CONFIRM_THRESHOLD) {
        confirmHighTdp(value, () => { void applyManualTdp(value); }, () => setTdpDraft(previous));
        return;
      }
      void applyManualTdp(value);
    }, 350);
  };

  const dropdownOptions = (items: Array<{ value: string; label: string }>) =>
    items.map((item) => ({ data: item.value, label: item.label }));

  return (
    <div>
      <PanelSection title="DeckPilot">
        <PanelSectionRow>
          <ToggleField
            label="Pin TDP for this game"
            description={!hasGame && !status?.manual_enabled ? "Requires a running game." : "Saved per game, power state, and display mode. Manual mode always wins."}
            checked={!!status?.manual_enabled}
            disabled={busy || (!status?.manual_enabled && !hasGame)}
            onChange={(value) => {
              if (value && tdpDraft > HIGH_TDP_CONFIRM_THRESHOLD) {
                confirmHighTdp(tdpDraft, () => { void runAction(() => setManualMode(value), "TDP pinned"); });
                return;
              }
              runAction(() => setManualMode(value), value ? "TDP pinned" : "Manual override disabled");
            }}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <SliderField
            label="Manual TDP"
            value={tdpDraft}
            min={4}
            max={25}
            step={1}
            showValue={true}
            valueSuffix=" W"
            disabled={busy || !status?.manual_enabled || !hasGame}
            onChange={scheduleManualTdp}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <ToggleField
            label="Automatic tuning"
            description="Finds the lowest sustainable TDP when reliable FPS telemetry is available."
            checked={!!status?.enabled}
            disabled={busy}
            onChange={(value) => runAction(() => setEnabled(value), value ? "Automatic tuning enabled" : "Automatic tuning disabled")}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <SliderField
            label="Target FPS"
            value={status?.target_fps ?? 40}
            min={30}
            max={60}
            step={10}
            notchCount={4}
            showValue={true}
            disabled={busy || !!status?.manual_enabled}
            onChange={(value) => {
              if (value === status?.target_fps) return;
              runAction(() => setTargetFps(value));
            }}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" disabled={busy || !!status?.manual_enabled} onClick={() => runAction(() => triggerTune(), "Tune requested")}>
            Tune / Re-evaluate now
          </ButtonItem>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" disabled={busy} onClick={() => runAction(() => resetProfile(), "Profile reset")}>
            Reset current profile
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>

      <PanelSection title="Status">
        {!settings.telemetry_enabled ? (
          <PanelSectionRow>
            <div style={{ fontSize: "12px", lineHeight: "1.4", opacity: 0.9 }}>
              <b>First run:</b> enable a MangoHud CSV or JSONL telemetry source below to use automatic tuning. Manual TDP pinning works without telemetry.
            </div>
          </PanelSectionRow>
        ) : null}
        <PanelSectionRow>
          <div style={{ fontSize: "12px", lineHeight: "1.4" }}>
            <div><b>Version:</b> {fmt(status?.version)}</div>
            <div><b>Mode:</b> {status?.manual_enabled ? "Manual" : status?.enabled ? "Automatic" : "Idle"}</div>
            <div><b>Phase:</b> {fmt(status?.phase)}</div>
            <div><b>Message:</b> {fmt(status?.message)}</div>
            <div><b>Applied TDP:</b> {status?.applied_tdp_w != null ? `${status.applied_tdp_w} W` : "unknown"}</div>
            {progress ? <div><b>Progress:</b> {fmt(progress.phase)}{progress.step != null ? ` step ${progress.step}` : ""}{progress.tdp_w != null ? ` · ${progress.tdp_w} W` : ""}</div> : null}
            <div><b>Current game:</b> {currentGame ? fmt(currentGame.name) : (app?.running ? fmt(app?.app_name || app?.app_id || "running") : "none detected")}</div>
            <div><b>Power:</b> {fmt(power?.source)}{power?.battery_percent != null ? ` (${power.battery_percent}%)` : ""}</div>
            <div><b>Display:</b> {fmt(display?.mode)}{display?.note ? ` (${display.note})` : ""}</div>
            {status?.last_error ? <div><b>Last error:</b> {fmt(status.last_error)}</div> : null}
          </div>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" icon={<FaSyncAlt />} disabled={busy} onClick={() => refresh()}>
            Refresh status
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>

      <PanelSection title="Saved profiles">
        <PanelSectionRow>
          <div style={{ fontSize: "12px", lineHeight: "1.4" }}>
            <div>{profiles.length} saved profile{profiles.length === 1 ? "" : "s"}</div>
            {profiles.slice(0, 6).map((profile) => {
              const key = profile.key || "";
              return (
                <div key={key} style={{ marginTop: "6px", borderTop: "1px solid #555", paddingTop: "6px" }}>
                  <div>
                    {fmt(profile.app_name || profile.app_id)} · {fmt(profile.power_source)} · {profile.tdp_w != null ? `${profile.tdp_w} W` : "unknown W"}
                  </div>
                  <ButtonItem layout="below" disabled={busy} onClick={() => runProfileAction(() => applyProfile(key), "Profile applied")}>Apply</ButtonItem>
                  <ButtonItem layout="below" disabled={busy} onClick={() => { setRenameKey(key); setRenameValue(profile.app_name || ""); }}>Rename</ButtonItem>
                  <ButtonItem
                    layout="below"
                    disabled={busy}
                    onClick={() => showModal(
                      <ConfirmModal
                        strTitle="Delete profile?"
                        strDescription={`Remove the saved profile for ${fmt(profile.app_name || profile.app_id)}?`}
                        strOKButtonText="Delete"
                        bDestructiveWarning={true}
                        onOK={() => {
                          runProfileAction(() => deleteProfile(key), "Profile deleted");
                        }}
                      />,
                    )}
                  >
                    Delete
                  </ButtonItem>
                </div>
              );
            })}
            {renameKey ? (
              <div style={{ marginTop: "8px" }}>
                <TextField label="New profile name" value={renameValue} onChange={(e) => setRenameValue(e.target.value)} />
                <ButtonItem
                  layout="below"
                  disabled={busy || !renameValue.trim()}
                  onClick={() => runProfileAction(() => renameProfile(renameKey, renameValue.trim()), "Profile renamed").then(() => setRenameKey(null))}
                >
                  Save name
                </ButtonItem>
                <ButtonItem layout="below" disabled={busy} onClick={() => setRenameKey(null)}>Cancel rename</ButtonItem>
              </div>
            ) : null}
          </div>
        </PanelSectionRow>
      </PanelSection>

      <PanelSection title="Telemetry">
        <PanelSectionRow>
          <ToggleField
            label="Enable frametime telemetry"
            description="Enable MangoHud CSV or JSONL file sampling for automatic tuning."
            checked={!!settings.telemetry_enabled}
            disabled={busy}
            onChange={(value) => runSettingsUpdate({ telemetry_enabled: value }, value ? "Telemetry enabled" : "Telemetry disabled")}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <Dropdown
            menuLabel="Telemetry format"
            selectedOption={settings.telemetry_format || "auto"}
            onChange={(option) => runSettingsUpdate({ telemetry_format: option.data })}
            rgOptions={dropdownOptions([
              { value: "auto", label: "Auto detect" },
              { value: "jsonl", label: "JSONL (fps.sample/1)" },
              { value: "mangohud_csv", label: "MangoHud CSV" },
            ])}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <TextField
            label="Telemetry file or folder"
            placeholder="/home/deck/mangologs"
            value={telemetryPathDraft}
            disabled={busy || !settings.telemetry_enabled}
            onChange={(e) => setTelemetryPathDraft(e.target.value)}
          />
          <ButtonItem layout="below" disabled={busy || !settings.telemetry_enabled} onClick={() => runSettingsUpdate({ telemetry_path: telemetryPathDraft }, "Telemetry path updated")}>
            Apply telemetry path
          </ButtonItem>
        </PanelSectionRow>
        <PanelSectionRow>
          <SliderField
            label="Telemetry stale timeout"
            value={settings.telemetry_stale_seconds ?? 5}
            min={1}
            max={30}
            step={1}
            showValue={true}
            valueSuffix=" s"
            disabled={busy}
            onChange={(value) => scheduleSettingsUpdate({ telemetry_stale_seconds: value })}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" disabled={busy || !settings.telemetry_enabled} onClick={runTelemetryTest}>
            Test telemetry for 3 seconds
          </ButtonItem>
          {telemetryTest ? (
            <div style={{ fontSize: "12px", lineHeight: "1.4", marginTop: "6px" }}>
              <div><b>Last test:</b> {telemetryTest.ok ? "passed" : "failed"}</div>
              {telemetryTest.window ? (
                <div>
                  Samples: {fmt(telemetryTest.window.sample_count)} · Avg FPS: {telemetryTest.window.avg_fps != null ? telemetryTest.window.avg_fps.toFixed(1) : "unknown"} · {fmt(telemetryTest.window.reason)}
                </div>
              ) : null}
            </div>
          ) : null}
        </PanelSectionRow>
        <PanelSectionRow>
          <div style={{ fontSize: "12px", lineHeight: "1.4" }}>
            <div><b>Status:</b> {telemetryLabel}</div>
            {telemetry?.path ? <div><b>Path:</b> {fmt(telemetry.path)}</div> : null}
            <div style={{ opacity: 0.8, marginTop: "6px" }}>
              JSONL schema: one line per sample with <code>frametime_ms</code> or <code>fps</code>. MangoHud CSV is detected by its <code>fps,frametime</code> header.
            </div>
          </div>
        </PanelSectionRow>
      </PanelSection>

      <PanelSection title="Safety & defaults">
        <PanelSectionRow>
          <ToggleField
            label="Restore on game exit"
            description="Restore original power caps when no game is running."
            checked={settings.restore_on_game_exit !== false}
            disabled={busy}
            onChange={(value) => runSettingsUpdate({ restore_on_game_exit: value })}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <SliderField
            label="Pause below battery"
            description="Restore defaults and stop tuning below this battery level."
            value={settings.pause_below_battery_percent ?? 10}
            min={5}
            max={50}
            step={5}
            showValue={true}
            valueSuffix=" %"
            disabled={busy}
            onChange={(value) => scheduleSettingsUpdate({ pause_below_battery_percent: value })}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <Dropdown
            menuLabel="Tuning aggressiveness"
            selectedOption={settings.aggressiveness || "balanced"}
            onChange={(option) => runSettingsUpdate({ aggressiveness: option.data })}
            rgOptions={dropdownOptions([
              { value: "gentle", label: "Gentle" },
              { value: "balanced", label: "Balanced" },
              { value: "aggressive", label: "Aggressive" },
            ])}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <SliderField label="TDP floor" value={safetyDraft.floor} min={3} max={15} step={1} showValue={true} valueSuffix=" W" disabled={busy}
            onChange={(value) => setSafetyDraft((draft) => ({ ...draft, floor: value }))} />
          <SliderField label="AC ceiling" value={safetyDraft.acCeiling} min={5} max={30} step={1} showValue={true} valueSuffix=" W" disabled={busy}
            onChange={(value) => setSafetyDraft((draft) => ({ ...draft, acCeiling: value }))} />
          <SliderField label="Battery ceiling" value={safetyDraft.batteryCeiling} min={4} max={25} step={1} showValue={true} valueSuffix=" W" disabled={busy}
            onChange={(value) => setSafetyDraft((draft) => ({ ...draft, batteryCeiling: value }))} />
          <ButtonItem layout="below" disabled={busy} onClick={() => runSettingsUpdate({
            floor_tdp_w: safetyDraft.floor,
            ac_ceiling_tdp_w: safetyDraft.acCeiling,
            battery_ceiling_tdp_w: safetyDraft.batteryCeiling,
          }, "Safety limits updated")}>Apply safety limits</ButtonItem>
        </PanelSectionRow>
        <PanelSectionRow>
          <SliderField
            label="AC default TDP"
            value={settings.ac_default_manual_tdp_w ?? 15}
            min={5}
            max={30}
            step={1}
            showValue={true}
            valueSuffix=" W"
            disabled={busy}
            onChange={(value) => scheduleSettingsUpdate({ ac_default_manual_tdp_w: value })}
          />
          <SliderField
            label="Battery default TDP"
            value={settings.battery_default_manual_tdp_w ?? 10}
            min={4}
            max={25}
            step={1}
            showValue={true}
            valueSuffix=" W"
            disabled={busy}
            onChange={(value) => scheduleSettingsUpdate({ battery_default_manual_tdp_w: value })}
          />
        </PanelSectionRow>
      </PanelSection>

      <PanelSection title="Render presets (recommendation only)">
        <PanelSectionRow>
          <Dropdown
            menuLabel="Render preset"
            selectedOption={settings.render_preset || "auto"}
            onChange={(option) => runSettingsUpdate({ render_preset: option.data })}
            rgOptions={renderPresets.map((preset) => ({ data: preset.id, label: preset.label }))}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <div style={{ fontSize: "12px", lineHeight: "1.4" }}>
            <div><b>Recommended:</b> {fmt(renderRecommendation?.label || "unknown")}</div>
            <div><b>Render:</b> {fmt(renderRecommendation?.render_resolution)}</div>
            <div><b>Upscaler:</b> {fmt(renderRecommendation?.upscaler)}</div>
            <div><b>FPS intent:</b> {fmt(renderRecommendation?.target_fps)}</div>
            {renderRecommendation?.notes ? <div style={{ opacity: 0.8 }}>{renderRecommendation.notes}</div> : null}
            {renderRecommendation?.launch_options_hint ? <div style={{ opacity: 0.8, marginTop: "4px" }}>{renderRecommendation.launch_options_hint}</div> : null}
            <div style={{ opacity: 0.8, marginTop: "6px" }}>DeckPilot does not modify game or system settings automatically. Apply launch options manually if desired.</div>
          </div>
        </PanelSectionRow>
      </PanelSection>

      <PanelSection title="Diagnostics">
        <PanelSectionRow>
          <TextField
            label="Recent events (copy for bug reports)"
            value={JSON.stringify(diagnostics.slice(-20), null, 2)}
            bShowCopyAction={true}
          />
        </PanelSectionRow>
      </PanelSection>
    </div>
  );
}

export default definePlugin(() => {
  const stopDetector = startCurrentGameDetection((game) => {
    const report = () => updateAppContext(
      game?.appId != null ? String(game.appId) : null,
      game?.name ?? null,
      !!game,
    );

    void report().catch(() => {
      setTimeout(() => {
        void report().catch((e) => console.error("DeckPilot game context sync failed", e));
      }, 1000);
    });
  });

  return {
    name: "DeckPilot",
    titleView: <div className={staticClasses.Title}>DeckPilot</div>,
    content: <Content />,
    icon: <FaBolt />,
    onDismount() {
      stopDetector();
    },
  };
});
