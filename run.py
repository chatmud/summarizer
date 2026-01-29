import uvicorn

if __name__ == "__main__":
    log_config = uvicorn.config.LOGGING_CONFIG
    log_config["loggers"]["uvicorn"] = {"handlers": ["default"], "level": "ERROR", "propagate": False}
    log_config["loggers"]["uvicorn.error"] = {"handlers": ["default"], "level": "ERROR", "propagate": False}
    log_config["loggers"]["uvicorn.access"] = {"handlers": ["default"], "level": "ERROR", "propagate": False}
    uvicorn.run("api.main:app", host="0.0.0.0", port=8005, reload=True)
