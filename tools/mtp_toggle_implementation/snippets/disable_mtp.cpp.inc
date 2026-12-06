#if defined(TW_HAS_MTP) && !defined(TW_HAS_LEGACY_MTP)
	if (e3_usb::Enabled()) {
		std::lock_guard<std::mutex> lock(e3_usb::operation_mutex);
		if (e3_usb::Rescuing())
			return false;
		e3_usb::Transition transition;
		if (!transition.Active())
			return false;
		DataManager::SetValue("tw_mtp_enabled", 0);
		const bool stopped = e3_usb::StopToNone(mtppid, mtp_write_fd);
		if (!stopped)
			return e3_usb::RestoreAdb(mtppid, mtp_write_fd);
		if (e3_usb::Rescuing() || !e3_usb::Set("sys.usb.config", "adb"))
			return false;
		const bool ready = e3_usb::Wait([] { return e3_usb::UsbReady(false); });
		if (!ready)
			LOGERR("E3 USB: disable finished without adb-only readiness\n");
		return ready;
	}
#endif
