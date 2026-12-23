// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * Minimal Lenovo GameZone WMI platform_profile driver for Lenovo LOQ 15APH8.
 * Exposes standard /sys/firmware/acpi/platform_profile:
 *   - quiet       (Blue LED, SmartFanMode = 1)
 *   - balanced    (White LED, SmartFanMode = 2)
 *   - performance (Red LED, SmartFanMode = 3)
 */

#include <linux/acpi.h>
#include <linux/bits.h>
#include <linux/init.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/platform_profile.h>
#include <linux/slab.h>
#include <linux/wmi.h>

#define LOQ_GAMEZONE_GUID "887B54E3-DDDC-4B2C-8B88-68A26A8835D0"

#define LOQ_GZ_METHOD_SET_SMART_FAN_MODE 0x2C
#define LOQ_GZ_METHOD_GET_SMART_FAN_MODE 0x2D

#define LOQ_FAN_MODE_QUIET       1
#define LOQ_FAN_MODE_BALANCED    2
#define LOQ_FAN_MODE_PERFORMANCE 3

struct loq_gz_priv {
	struct wmi_device *wdev;
	struct mutex lock; /* serializes WMI calls */
	struct platform_profile_handler pprof;
};

static int loq_gz_eval_u32(struct wmi_device *wdev, u32 method_id,
			   u32 arg, u32 *ret_val)
{
	struct acpi_buffer in = {
		.length = sizeof(arg),
		.pointer = &arg,
	};
	struct acpi_buffer out = {
		.length = ACPI_ALLOCATE_BUFFER,
		.pointer = NULL,
	};
	union acpi_object *obj;
	acpi_status status;
	int ret = 0;

	status = wmidev_evaluate_method(wdev, 0, method_id, &in, &out);
	if (ACPI_FAILURE(status)) {
		dev_err(&wdev->dev, "WMI method 0x%x failed: %s\n",
			method_id, acpi_format_exception(status));
		kfree(out.pointer);
		return -EIO;
	}

	if (!ret_val) {
		kfree(out.pointer);
		return 0;
	}

	obj = out.pointer;
	if (!obj) {
		return -ENODATA;
	}

	if (obj->type == ACPI_TYPE_INTEGER) {
		*ret_val = (u32)obj->integer.value;
	} else if (obj->type == ACPI_TYPE_BUFFER && obj->buffer.length >= sizeof(u32)) {
		memcpy(ret_val, obj->buffer.pointer, sizeof(u32));
	} else {
		dev_warn(&wdev->dev, "Unexpected ACPI return type %u for method 0x%x\n",
			 obj->type, method_id);
		ret = -EPROTO;
	}

	kfree(out.pointer);
	return ret;
}

static int loq_gz_profile_get(struct platform_profile_handler *pprof,
			      enum platform_profile_option *profile)
{
	struct loq_gz_priv *priv = container_of(pprof, struct loq_gz_priv, pprof);
	u32 mode = 0;
	int err;

	mutex_lock(&priv->lock);
	err = loq_gz_eval_u32(priv->wdev, LOQ_GZ_METHOD_GET_SMART_FAN_MODE, 0, &mode);
	mutex_unlock(&priv->lock);
	if (err)
		return err;

	switch (mode) {
	case LOQ_FAN_MODE_QUIET:
		*profile = PLATFORM_PROFILE_QUIET;
		break;
	case LOQ_FAN_MODE_BALANCED:
		*profile = PLATFORM_PROFILE_BALANCED;
		break;
	case LOQ_FAN_MODE_PERFORMANCE:
		*profile = PLATFORM_PROFILE_PERFORMANCE;
		break;
	default:
		*profile = PLATFORM_PROFILE_BALANCED;
		break;
	}

	return 0;
}

static int loq_gz_profile_set(struct platform_profile_handler *pprof,
			      enum platform_profile_option profile)
{
	struct loq_gz_priv *priv = container_of(pprof, struct loq_gz_priv, pprof);
	u32 mode;
	int err;

	switch (profile) {
	case PLATFORM_PROFILE_QUIET:
		mode = LOQ_FAN_MODE_QUIET;
		break;
	case PLATFORM_PROFILE_BALANCED:
		mode = LOQ_FAN_MODE_BALANCED;
		break;
	case PLATFORM_PROFILE_PERFORMANCE:
		mode = LOQ_FAN_MODE_PERFORMANCE;
		break;
	default:
		return -EOPNOTSUPP;
	}

	mutex_lock(&priv->lock);
	err = loq_gz_eval_u32(priv->wdev, LOQ_GZ_METHOD_SET_SMART_FAN_MODE, mode, NULL);
	mutex_unlock(&priv->lock);
	if (err)
		return err;

	platform_profile_notify();
	return 0;
}

static int loq_gz_probe(struct wmi_device *wdev, const void *context)
{
	struct loq_gz_priv *priv;
	int err;

	priv = devm_kzalloc(&wdev->dev, sizeof(*priv), GFP_KERNEL);
	if (!priv)
		return -ENOMEM;

	priv->wdev = wdev;
	mutex_init(&priv->lock);

	priv->pprof.profile_get = loq_gz_profile_get;
	priv->pprof.profile_set = loq_gz_profile_set;
	set_bit(PLATFORM_PROFILE_QUIET, priv->pprof.choices);
	set_bit(PLATFORM_PROFILE_BALANCED, priv->pprof.choices);
	set_bit(PLATFORM_PROFILE_PERFORMANCE, priv->pprof.choices);

	dev_set_drvdata(&wdev->dev, priv);

	err = platform_profile_register(&priv->pprof);
	if (err) {
		dev_err(&wdev->dev, "Failed to register platform_profile: %d\n", err);
		return err;
	}

	dev_info(&wdev->dev, "LOQ GameZone WMI platform_profile registered\n");
	return 0;
}

static void loq_gz_remove(struct wmi_device *wdev)
{
	platform_profile_remove();
}

static const struct wmi_device_id loq_gz_id_table[] = {
	{ .guid_string = LOQ_GAMEZONE_GUID },
	{ }
};
MODULE_DEVICE_TABLE(wmi, loq_gz_id_table);

static struct wmi_driver loq_gz_driver = {
	.driver = {
		.name = "loq-gamezone-wmi",
	},
	.id_table = loq_gz_id_table,
	.probe = loq_gz_probe,
	.remove = loq_gz_remove,
};

module_wmi_driver(loq_gz_driver);

MODULE_AUTHOR("LOQ Power Manager");
MODULE_DESCRIPTION("Minimal Lenovo GameZone WMI platform_profile driver for LOQ 15APH8");
MODULE_LICENSE("GPL");
