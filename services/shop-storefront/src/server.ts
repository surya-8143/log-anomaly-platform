/** Starts the storefront. `npm run dev` runs this file directly on Node 24. */
import { buildApp } from "./app.ts";
import { loadConfig, type Config } from "./config.ts";
import { createLogger } from "./logger.ts";

let config: Config;
try {
  config = loadConfig();
} catch (error) {
  // One JSON line and exit code 2, as orders and payments do, not a stack trace.
  const detail = error instanceof Error ? error.message : String(error);
  createLogger("info").fatal({ detail }, "invalid settings");
  process.exit(2);
}
const logger = createLogger(config.logLevel);
const app = buildApp({ config, logger });

// Compose and Kubernetes stop a container with SIGTERM: finish open requests, then exit.
for (const signal of ["SIGTERM", "SIGINT"] as const) {
  process.once(signal, () => {
    app.log.info({ signal }, "storefront stopping");
    app.close().then(
      () => process.exit(0),
      (error: unknown) => {
        app.log.error({ err: error }, "storefront did not stop cleanly");
        process.exit(1);
      },
    );
  });
}

app.log.info(
  {
    port: config.port,
    orders_url: config.ordersUrl,
    max_carts: config.maxCarts,
    fault_hooks: config.faultToken !== "",
  },
  "storefront starting",
);
try {
  await app.listen({ host: config.host, port: config.port }); // logs "storefront started"
} catch (error) {
  app.log.fatal({ err: error }, "storefront failed to start");
  process.exit(1);
}
