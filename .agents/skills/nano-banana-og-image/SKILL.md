---
name: nano-banana-og-image
description: Generate Open Graph images through the fal Nano Banana queue with workspace brand context, configurable output, and local crop controls.
---

# Nano Banana Open Graph Image

Use this skill when the user requests this type of image with Nano Banana/fal.
Read the [prompt inputs](references/prompt-template.md) when composing the image.
Run the script by its installed path from the user's project workspace. Customer
style guides, `.env`, logos, manifests and generated images belong in that workspace.

Before generation, inspect `seo-machine/scripts/preflight.py` when available and
check `curl`, `jq`, `magick` (unless `--no-resize`) and `FAL_API_KEY` in the
workspace environment or `.env`. Missing setup blocks generation. Confirm the
requested model and cost allowance before a paid run; `--dry-run` makes no calls.

```bash
bash <skill>/scripts/generate_og_image.sh \
  --title "Content planning" --headline "PLAN USEFUL CONTENT" \
  --subtitle "From questions to a focused brief" --subject "an editorial planning board" \
  --output output/images/content-planning.jpg --dry-run
```

Defaults: `context/style-guide.md` (override with `--style-guide` or
`SEO_IMAGE_STYLE_GUIDE`), neutral editorial styling, `output/images/` (override
with `SEO_IMAGE_OUTPUT_DIR` or `--output`). Paths resolve from the working
directory. Blog and OG outputs crop to 1200×630; infographics default to
1536×2048 with configurable aspect/resize. No logo is applied unless a logo path
is explicitly supplied. Custom prompt, negative prompt and seed flags are supported.
The script refuses to overwrite an existing output.

Inspect the rendered image for spelling, crop, anatomy and faithful subject
representation. An image generation receipt is not a publishing receipt.

For batches, copy [the example TSV](references/high-intent-pages.tsv) into the
workspace, then run `generate_og_images_batch.sh --manifest workspace.tsv --dry-run`.
Columns: output path, title, headline, subtitle, subject, badge. Use `--only REGEX`
and `--seed-offset INTEGER` for bounded reruns. Review the manifest and approve
the entire batch allowance before removing `--dry-run`.
