def _review_impl(ctx):
    executable = ctx.actions.declare_file(ctx.label.name)
    binary = ctx.executable.binary
    [axioms] = [file for file in ctx.files.binary if file.extension == "axioms"]
    ctx.actions.run_shell(
        inputs = ctx.files.binary + ctx.files._ffi + [ctx.file._check],
        outputs = [executable],
        arguments = [ctx.file._check.path, axioms.path, binary.path, executable.path],
        command = 'bash "$1" "$2" && cp "$3" "$4"',
        mnemonic = "CheckNanioFFI",
        progress_message = "Checking C declarations and operation codes for %{label}",
    )
    return [DefaultInfo(executable = executable)]

reviewed_example = rule(
    implementation = _review_impl,
    executable = True,
    attrs = {
        "binary": attr.label(executable = True, cfg = "target", mandatory = True),
        "_ffi": attr.label(default = "//:ffi_review"),
        "_check": attr.label(default = "//:tools/check-ffi.sh", allow_single_file = True),
    },
)
