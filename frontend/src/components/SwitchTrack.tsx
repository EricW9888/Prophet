/**
 * The track and knob drawn inside an on/off button (`role="switch"`), in the
 * theme's colours, so every switch in Prophet looks and reads the same.
 */
export default function SwitchTrack({ on }: { on: boolean }) {
  return (
    <span aria-hidden="true" className={`relative h-4 w-7 shrink-0 rounded-full transition-colors ${on ? "bg-positive" : "bg-line-strong"}`}>
      <span className={`absolute left-0.5 top-0.5 h-3 w-3 rounded-full bg-panel shadow-sm transition-transform ${on ? "translate-x-3" : "translate-x-0"}`} />
    </span>
  );
}
