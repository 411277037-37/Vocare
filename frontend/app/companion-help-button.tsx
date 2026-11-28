import { Siren } from "lucide-react";

export function CompanionHelpButton({ onHelp }: { onHelp: () => void }) {
  return <button type="button" className="face-help-button avatar-help-button"
    onClick={onHelp} aria-label="我需要幫助" title="我需要幫助">
    <Siren aria-hidden="true" />
  </button>;
}
