import os
import cloudinary
import cloudinary.uploader
from dotenv import load_dotenv

load_dotenv()

cloudinary.config(
    cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME"),
    api_key=os.getenv("CLOUDINARY_API_KEY"),
    api_secret=os.getenv("CLOUDINARY_API_SECRET"),
    secure=True,
)

MEDIA_ROOT = "media"
MAX_BYTES = 10 * 1024 * 1024  # 10 MB free-tier limit

for root, dirs, files in os.walk(MEDIA_ROOT):
    for file in files:
        local_path = os.path.join(root, file)
        if os.path.getsize(local_path) > MAX_BYTES:
            print(f"SKIPPED (over 10 MB): {local_path}")
            continue

        rel_path = os.path.relpath(local_path, MEDIA_ROOT).replace("\\", "/")
        ext = os.path.splitext(file)[1].lower()

        if ext == ".pdf":
            resource_type = "raw"
            public_id = "media/" + rel_path  # keeps .pdf at the end
        else:
            resource_type = "image"
            public_id = "media/" + os.path.splitext(rel_path)[0]

        print(f"Uploading {public_id} ({resource_type})...")
        try:
            cloudinary.uploader.upload(
                local_path,
                public_id=public_id,
                resource_type=resource_type,
                overwrite=True,
                unique_filename=False,
            )
        except Exception as e:
            print(f"FAILED {rel_path}: {e}")

print("Done! All eligible media files uploaded to Cloudinary.")