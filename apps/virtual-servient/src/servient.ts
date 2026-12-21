import type { IncomingMessage, ServerResponse } from "node:http";

import wotCoap from "@node-wot/binding-coap";
import wotHttp from "@node-wot/binding-http";
import wotMBus from "@node-wot/binding-mbus";
import wotModbus from "@node-wot/binding-modbus";
import wotMqtt from "@node-wot/binding-mqtt";
import wotCore from "@node-wot/core";

import { config } from "./config.js";
import log from "./logger.js";

const { Servient } = wotCore as any;
const { HttpClientFactory, HttpsClientFactory, HttpServer } = wotHttp as any;
const { CoapClientFactory, CoapsClientFactory } = wotCoap as any;
const { MBusClientFactory } = wotMBus as any;
const { ModbusClientFactory } = wotModbus as any;
const { MqttClientFactory, MqttsClientFactory } = wotMqtt as any;

let wotPromise: Promise<any> | null = null;
let servientInstance: any = null;

/**
 * No client for "file": virtual Things follow the events of Things that the
 * admins of every tenant write, and such a form would give them the files of
 * this process, with the token it calls WoTBot with.
 */
export function registerFactories(servient: any): void {
  servient.addClientFactory(new HttpClientFactory());
  servient.addClientFactory(new HttpsClientFactory());
  servient.addClientFactory(new CoapClientFactory());
  servient.addClientFactory(new CoapsClientFactory());
  servient.addClientFactory(new MBusClientFactory());
  servient.addClientFactory(new ModbusClientFactory());
  servient.addClientFactory(new MqttClientFactory());
  servient.addClientFactory(new MqttsClientFactory());
}

/**
 * Answers the requests that node-wot's HTTP server fails on.
 *
 * Its request handler and its routes are asynchronous, and it waits for neither.
 * If one failed, for example on "GET //" or a "%" that is not followed by a
 * code, nothing caught that, and it ended the process and with it the virtual
 * Things of every tenant. Errors of our own handlers do not get here: the
 * routes answer those themselves.
 */
function refuseFailedRequests(server: any): void {
  const refuse = (request: IncomingMessage, response: ServerResponse) => {
    return (error: unknown) => {
      log.warn(`Refused ${request.method} ${request.url}: ${error}`);
      if (response.headersSent) {
        response.destroy();
        return;
      }
      response.writeHead(400);
      response.end("Bad Request");
    };
  };
  const handleRequest = server.handleRequest.bind(server);
  server.handleRequest = (request: IncomingMessage, response: ServerResponse) =>
    handleRequest(request, response).catch(refuse(request, response));
  const lookup = server.router.lookup.bind(server.router);
  server.router.lookup = (
    request: IncomingMessage,
    response: ServerResponse,
    context: unknown,
  ) =>
    Promise.resolve(lookup(request, response, context)).catch(
      refuse(request, response),
    );
}

/** Starts or returns the shared node-wot producer runtime. */
export async function getWot(): Promise<any> {
  if (!wotPromise) {
    wotPromise = (async () => {
      const servient = new Servient();
      registerFactories(servient);
      const serverOptions: Record<string, unknown> = {
        port: config.wotPort,
        address: config.wotHost,
      };
      if (config.publicBaseUrl) {
        serverOptions.baseUri = config.publicBaseUrl;
      }
      const server = new HttpServer(serverOptions);
      refuseFailedRequests(server);
      servient.addServer(server);
      const wot = await servient.start();
      servientInstance = servient;
      log.info(
        `virtual-servient WoT producer listening on ${config.wotHost}:${config.wotPort}`,
      );
      return wot;
    })().catch((error) => {
      wotPromise = null;
      throw error;
    });
  }
  return wotPromise;
}

/** Shuts down the node-wot producer runtime. */
export async function shutdownWot(): Promise<void> {
  await servientInstance?.shutdown?.().catch(() => undefined);
}
