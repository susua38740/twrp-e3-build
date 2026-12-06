#if defined(TW_HAS_MTP) && !defined(TW_HAS_LEGACY_MTP)
	if (e3_usb::Enabled()) {
		std::lock_guard<std::mutex> lock(e3_usb::operation_mutex);
		if (e3_usb::Rescuing())
			return false;
		e3_usb::Transition transition;
		if (!transition.Active())
			return false;
		if (e3_usb::ChildAlive(mtppid) && e3_usb::UsbReady(true) &&
			e3_usb::Get("sys.usb.e3.mtp_start_status") == "started") {
			DataManager::SetValue("tw_mtp_enabled", 1);
			return true;
		}
		DataManager::SetValue("tw_mtp_enabled", 0);
		if (!e3_usb::StopToNone(mtppid, mtp_write_fd)) {
			e3_usb::RestoreAdb(mtppid, mtp_write_fd);
			return false;
		}
		int mtppipe[2];
		if (pipe(mtppipe) < 0) {
			LOGERR("E3 USB: MTP pipe failed errno=%d\n", errno);
			e3_usb::RestoreAdb(mtppid, mtp_write_fd);
			return false;
		}
		if (e3_usb::Rescuing() || !e3_usb::Set("sys.usb.e3.mtp_start_status", "starting") ||
			e3_usb::Rescuing() || !e3_usb::Set("sys.usb.config", "mtp,adb")) {
			close(mtppipe[0]);
			close(mtppipe[1]);
			e3_usb::RestoreAdb(mtppid, mtp_write_fd);
			return false;
		}
		twrpMtp *mtp = new twrpMtp(DataManager::GetIntValue("tw_mtp_debug"));
		mtppid = mtp->forkserver(mtppipe);
		close(mtppipe[0]);
		if (mtppid <= 0) {
			close(mtppipe[1]);
			e3_usb::RestoreAdb(mtppid, mtp_write_fd);
			return false;
		}
		mtp_write_fd = mtppipe[1];
		bool startup_failed = false;
		const bool ready = e3_usb::Wait([&] {
			const std::string status = e3_usb::Get("sys.usb.e3.mtp_start_status");
			if (!e3_usb::ChildAlive(mtppid) || status == "ep0_error" || status == "descriptor_error") {
				startup_failed = true;
				return true;
			}
			// start_error may recover through the retained-ep0 outer retry loop.
			return status == "started" && e3_usb::UsbReady(true);
		});
		if (!ready || startup_failed || e3_usb::Rescuing()) {
			LOGERR("E3 USB: MTP startup failed status=%s config=%s state=%s\n",
				e3_usb::Get("sys.usb.e3.mtp_start_status").c_str(),
				e3_usb::Get("sys.usb.config").c_str(), e3_usb::Get("sys.usb.state").c_str());
			if (e3_usb::Rescuing())
				e3_usb::StopChild(mtppid, mtp_write_fd);
			else
				e3_usb::RestoreAdb(mtppid, mtp_write_fd);
			return false;
		}
		DataManager::SetValue("tw_mtp_enabled", 1);
		Add_All_MTP_Storage();
		return true;
	}
#endif
