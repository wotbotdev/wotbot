import log from "./logger.js";

/** The slice of a node-wot ExposedThing the servient actually drives. */
export interface ExposedThing {
  emitEvent(eventName: string, payload: unknown): void;
  setPropertyReadHandler(name: string, handler: () => Promise<unknown>): void;
  setActionHandler(
    name: string,
    handler: (input: unknown) => Promise<unknown>,
  ): void;
  expose(): Promise<void>;
  destroy?(): Promise<void> | void;
  unexpose?(): Promise<void> | void;
  getThingDescription?(): unknown;
}

/**
 * Lets subscribers and observers disconnect whenever they like.
 *
 * node-wot's HTTP server removes a subscription when its connection closes and
 * when nothing happened for an hour, and destroying a Thing removes all of them.
 * Removing one a second time throws. Nothing catches that there, so it ended the
 * process and with it the virtual Things of every tenant.
 */
export function tolerateEndedSubscriptions(thing: object): void {
  const methods = thing as Record<string, (...args: unknown[]) => void>;
  for (const name of ["handleUnsubscribeEvent", "handleUnobserveProperty"]) {
    const remove = methods[name];
    // Not enumerable, because node-wot copies the Thing's fields into its TD.
    Object.defineProperty(thing, name, {
      value: (...args: unknown[]) => {
        try {
          remove.apply(thing, args);
        } catch (error) {
          log.debug(`Subscription had already ended: ${error}`);
        }
      },
    });
  }
}

/** A subscription handle returned by node-wot's subscribeEvent. */
export interface EventSubscription {
  stop?: () => Promise<void>;
}

/**
 * node-wot hands interaction inputs/outputs as InteractionOutput objects whose
 * payload is read through a ``value()`` method; unwrap to the raw JSON value.
 */
export async function decodeInteractionValue(value: unknown): Promise<unknown> {
  if (
    value &&
    typeof value === "object" &&
    typeof (value as { value?: unknown }).value === "function"
  ) {
    return (value as { value: () => unknown }).value();
  }
  return value;
}

/** Formats an error, appending any structured HTTP response body. */
export function errorDetail(error: unknown): string {
  const response = (error as { response?: { data?: unknown } })?.response;
  if (response?.data !== undefined) {
    const data =
      typeof response.data === "string"
        ? response.data
        : JSON.stringify(response.data);
    return `${error} response=${data}`;
  }
  return String(error);
}
