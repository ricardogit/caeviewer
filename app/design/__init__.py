"""Design module — new-generation CAE with integrated design graph."""

__version__ = '1.0.0'


def register_design_blueprints(app):
    """Register all 8 Design-module blueprints."""
    from app.design.api import (
        graph_routes,
        solver_routes,
        material_routes,
        topology_routes,
        rom_routes,
        validation_routes,
        traceability_routes,
        env_routes,
        post_routes,
        explore_routes,
        assembly_routes,
        twin_routes,
        learn_routes,
        frame_routes,
        template_routes,
    )
    # strict_slashes=False allows both /api/design/graph and /api/design/graph/
    app.register_blueprint(graph_routes.bp,        url_prefix='/api/design/graph', strict_slashes=False)
    app.register_blueprint(solver_routes.bp,       url_prefix='/api/design/solver', strict_slashes=False)
    app.register_blueprint(material_routes.bp,     url_prefix='/api/design/material', strict_slashes=False)
    app.register_blueprint(topology_routes.bp,     url_prefix='/api/design/topology', strict_slashes=False)
    app.register_blueprint(rom_routes.bp,          url_prefix='/api/design/rom', strict_slashes=False)
    app.register_blueprint(validation_routes.bp,   url_prefix='/api/design/validation', strict_slashes=False)
    app.register_blueprint(traceability_routes.bp, url_prefix='/api/design/traceability', strict_slashes=False)
    app.register_blueprint(env_routes.bp,          url_prefix='/api/design/env', strict_slashes=False)
    app.register_blueprint(post_routes.bp,         url_prefix='/api/design/post', strict_slashes=False)
    app.register_blueprint(explore_routes.bp,      url_prefix='/api/design/explore', strict_slashes=False)
    app.register_blueprint(assembly_routes.bp,     url_prefix='/api/design/assembly', strict_slashes=False)
    app.register_blueprint(twin_routes.bp,         url_prefix='/api/design/twin', strict_slashes=False)
    app.register_blueprint(learn_routes.bp,        url_prefix='/api/design/learn', strict_slashes=False)
    app.register_blueprint(frame_routes.bp,        url_prefix='/api/design/frame', strict_slashes=False)
    app.register_blueprint(template_routes.bp,     url_prefix='/api/design/templates', strict_slashes=False)
    from flask import jsonify
    from app.design.services.inputs.guard import IncompatibleStudy

    @app.errorhandler(IncompatibleStudy)                  # FASE 11.15: enqueue-time compatibility check
    def _incompatible(e):
        return jsonify(e.to_dict()), 422
    import click
    from flask.cli import AppGroup
    group = AppGroup('inputs', help='Input validation (FASE 11.15)')

    @group.command('audit')
    def audit_cmd():
        """List saved nodes whose properties break the input schema (they block their study's runs)."""
        from app.design.services.inputs.guard import audit
        rows = audit()
        for r in rows:
            click.echo(f"  {r['graph'] or r['graph_id']} · {r['node_type']}: {r['message']}")
        click.echo(f'{len(rows)} nodo(s) con datos inválidos.')
    app.cli.add_command(group)
    print(f"[OK] Design module v{__version__} — 11 blueprints at /api/design/*")
    return app
