"""Run Frame Review locally."""

import uvicorn


def main():
    uvicorn.run("frame_review.webapp:app", host="127.0.0.1", port=8080, access_log=False)


if __name__ == "__main__":
    main()
