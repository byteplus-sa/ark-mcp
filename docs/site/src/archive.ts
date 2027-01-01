import { defineRouteMiddleware } from "@astrojs/starlight/route-data";

export const onRequest = defineRouteMiddleware(({ locals }) => {
  const route = locals.starlightRoute;
  route.editUrl = undefined;
  route.entry.data.banner = {
    content:
      '<strong>Ark MCP is discontinued.</strong> These docs are archived. No further security updates will be provided. <a href="https://byteplus-sa.github.io/seed-mcp-docs/">Switch to BytePlus Seed MCP</a>.',
  };
});
