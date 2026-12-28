export async function GET() {
  return Response.json({
    adminConfigured: Boolean(process.env.MODELMESH_DEV_ADMIN_TOKEN),
    inferenceConfigured: Boolean(process.env.MODELMESH_DEV_INFERENCE_KEY),
  });
}
