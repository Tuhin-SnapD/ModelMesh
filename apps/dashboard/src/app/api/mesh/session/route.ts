export async function GET() {
  const allowDev = process.env.NODE_ENV !== "production";
  return Response.json({
    adminConfigured: allowDev && Boolean(process.env.MODELMESH_DEV_ADMIN_TOKEN),
    inferenceConfigured: allowDev && Boolean(process.env.MODELMESH_DEV_INFERENCE_KEY),
  });
}
