import { useEffect, useState } from "react";

export type TaipeiGreeting = "早安" | "午安" | "晚安";

const taipeiHourFormatter = new Intl.DateTimeFormat("en-US", {
  hour: "2-digit",
  hourCycle: "h23",
  timeZone: "Asia/Taipei",
});

export function getGreetingForTaipeiTime(date: Date): TaipeiGreeting {
  const hourPart = taipeiHourFormatter
    .formatToParts(date)
    .find(part => part.type === "hour");
  const hour = Number(hourPart?.value);
  if (hour >= 5 && hour < 12) return "早安";
  if (hour >= 12 && hour < 18) return "午安";
  return "晚安";
}

export function useTaipeiGreeting(): TaipeiGreeting {
  const [greeting, setGreeting] = useState<TaipeiGreeting>("午安");

  useEffect(() => {
    const update = () => setGreeting(getGreetingForTaipeiTime(new Date()));
    update();
    const timer = window.setInterval(update, 60_000);
    return () => window.clearInterval(timer);
  }, []);

  return greeting;
}
