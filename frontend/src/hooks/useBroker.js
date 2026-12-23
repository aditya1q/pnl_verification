import { useSyncExternalStore } from "react";
import { getBroker, onBrokerChange, setBroker } from "@/api/client";

export const BROKERS = [{ value: "MOTILAL", label: "Motilal" }, { value: "HKKR", label: "HKKR" }];

export function brokerLabel(value) {
  return BROKERS.find((b) => b.value === value)?.label || value;
}

// [current broker, setBroker]. Every API request carries the current broker.
export function useBroker() {
  return [useSyncExternalStore(onBrokerChange, getBroker), setBroker];
}
