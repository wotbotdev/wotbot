type WotBridgeOp =
  | 'readProperty'
  | 'writeProperty'
  | 'invokeAction'
  | 'observeProperty'
  | 'subscribeEvent';

export type WotCapability = {
  thingId: string;
  affordances: string[];
  ops: WotBridgeOp[];
};

/** True when an op on a given thing/affordance is allowed by the allowlist. */
export function isInteractionAllowed(
  capabilities: WotCapability[],
  op: string,
  thingId: string,
  affordanceName: string,
): boolean {
  return capabilities.some((capability) => {
    if (capability.thingId !== thingId) {
      return false;
    }
    if (!(capability.ops as readonly string[]).includes(op)) {
      return false;
    }
    // An empty affordance list means "any affordance on this thing".
    if (!capability.affordances.length) {
      return true;
    }
    return capability.affordances.includes(affordanceName);
  });
}
